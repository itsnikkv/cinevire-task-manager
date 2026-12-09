"""Durable task state; no Slack dependencies. All timestamps stored in UTC."""
import sqlite3, re, json, threading
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from contextlib import contextmanager
IST=ZoneInfo('Asia/Kolkata')
TERMINAL={'Approved','Cancelled'}
ACTIVE={'Assigned','In Progress','Paused','Blocked','Ready for Review','Revisions Required'}
PRIORITIES={'P0','P1','P2','P3'}
USER_RE=re.compile(r'^[UW][A-Z0-9]+$')
URL_RE=re.compile(r'^https?://[^\s<>|]+$',re.I)

def now(): return datetime.now(timezone.utc)
def stamp(dt=None): return (dt or now()).astimezone(timezone.utc).isoformat(timespec='seconds')
def local(s): return datetime.fromisoformat(s).astimezone(IST).strftime('%d %b %Y, %H:%M IST') if s else 'No deadline'
def uid(s):
    m=re.fullmatch(r'<@([UW][A-Z0-9]+)(?:\|[^>]+)?>',s.strip())
    v=m.group(1) if m else s.strip()
    if not USER_RE.fullmatch(v): raise ValueError('Use a Slack member mention or member ID.')
    return v

def deadline(s):
    if s.lower() in ('none','-'): return None
    try: return stamp(datetime.strptime(s,'%Y-%m-%d %H:%M').replace(tzinfo=IST))
    except ValueError: raise ValueError('Deadline must be YYYY-MM-DD HH:MM in IST, or none.') from None

def clean(s,limit=500):
    s=s.strip()
    if not s or len(s)>limit: raise ValueError(f'Text must contain 1–{limit} characters.')
    return s

def link(s):
    if s.startswith("<") and s.endswith(">"):
        s=s[1:-1].split("|",1)[0]
    if not URL_RE.fullmatch(s) or len(s)>2000: raise ValueError('Use a valid http(s) link.')
    return s

class Tracker:
    def __init__(self,path):
        self.lock=threading.RLock(); self.db=sqlite3.connect(path,check_same_thread=False,timeout=15)
        self.db.row_factory=sqlite3.Row
        self.db.executescript('''PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS allowed(user_id TEXT PRIMARY KEY, added_by TEXT NOT NULL, added_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, project TEXT NOT NULL, owner TEXT NOT NULL, assigned_by TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, due TEXT, priority TEXT NOT NULL, status TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', source TEXT, render TEXT, version INTEGER NOT NULL DEFAULT 0, reviewer TEXT, approved_at TEXT);
        CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER REFERENCES tasks(id), actor TEXT NOT NULL, action TEXT NOT NULL, at TEXT NOT NULL, before_json TEXT, after_json TEXT);
        CREATE TABLE IF NOT EXISTS processed(key TEXT PRIMARY KEY, result TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS notices(key TEXT PRIMARY KEY, kind TEXT NOT NULL, user_id TEXT, task_id INTEGER, created_at TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending', error TEXT);
        CREATE TABLE IF NOT EXISTS sync_channels(channel TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS task_channels(task_id INTEGER PRIMARY KEY REFERENCES tasks(id), channel TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sync_payload(key TEXT PRIMARY KEY, channel TEXT NOT NULL, snapshot TEXT NOT NULL, action TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_tasks_owner ON tasks(owner,status);
        ''');
        if 'progress_text' not in {r[1] for r in self.db.execute('PRAGMA table_info(tasks)')}:
            self.db.execute("ALTER TABLE tasks ADD COLUMN progress_text TEXT NOT NULL DEFAULT ''")
        for col,typ in [('shared_id','INTEGER'),('segment','TEXT')]:
            if col not in {r[1] for r in self.db.execute('PRAGMA table_info(tasks)')}:self.db.execute('ALTER TABLE tasks ADD COLUMN '+col+' '+typ)
        self.db.executescript('''CREATE TABLE IF NOT EXISTS shared_videos(id INTEGER PRIMARY KEY AUTOINCREMENT,title TEXT NOT NULL,project TEXT NOT NULL,submitter TEXT,created_at TEXT NOT NULL,review_channel TEXT,review_thread TEXT,last_review_ts TEXT);
        CREATE TABLE IF NOT EXISTS review_roots(channel TEXT,ts TEXT,title TEXT,PRIMARY KEY(channel,ts));
        CREATE TABLE IF NOT EXISTS shared_review_alerts(key TEXT PRIMARY KEY,body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS single_review_threads(channel TEXT NOT NULL,thread TEXT NOT NULL,task_id INTEGER NOT NULL REFERENCES tasks(id),last_review_ts TEXT NOT NULL,PRIMARY KEY(channel,thread));
        CREATE INDEX IF NOT EXISTS idx_tasks_shared ON tasks(shared_id);''')
        self.db.commit()
        # V5.6.2 permitted only one thread per task. Preserve all existing bindings
        # but allow additional verified threads for the same task, atomically.
        unique_task=any(idx['unique'] and [r['name'] for r in self.db.execute('PRAGMA index_info('+idx['name']+')')]==['task_id'] for idx in self.db.execute('PRAGMA index_list(single_review_threads)').fetchall())
        if unique_task:
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                self.db.execute('ALTER TABLE single_review_threads RENAME TO single_review_threads_v562')
                self.db.execute('CREATE TABLE single_review_threads(channel TEXT NOT NULL,thread TEXT NOT NULL,task_id INTEGER NOT NULL REFERENCES tasks(id),last_review_ts TEXT NOT NULL,PRIMARY KEY(channel,thread))')
                self.db.execute('INSERT INTO single_review_threads SELECT channel,thread,task_id,last_review_ts FROM single_review_threads_v562')
                self.db.execute('DROP TABLE single_review_threads_v562')
        self.db.execute('CREATE INDEX IF NOT EXISTS idx_single_review_task ON single_review_threads(task_id)')
        self.db.commit()
    @contextmanager
    def tx(self):
        with self.lock:
            with self.db:
                yield self.db
    def allowed(self):
        with self.lock: return {r[0] for r in self.db.execute('SELECT user_id FROM allowed')}
    def _audit(self,c,task,actor,action,before=None,after=None):
        c.execute('INSERT INTO audit(task_id,actor,action,at,before_json,after_json) VALUES(?,?,?,?,?,?)',(task,actor,action,stamp(),json.dumps(dict(before)) if before else None,json.dumps(dict(after)) if after else None))
    def _get(self,c,task):
        try: n=int(str(task).upper().removeprefix('CV-'))
        except ValueError: raise ValueError('Use task ID CV-123.') from None
        row=c.execute('SELECT * FROM tasks WHERE id=?',(n,)).fetchone()
        if not row: raise ValueError('Task not found.')
        return row
    def get(self,task):
        with self.lock: return dict(self._get(self.db,task))
    def rows(self,owner=None,include_closed=False):
        sql='SELECT * FROM tasks WHERE 1=1'; params=[]
        if owner: sql+=' AND owner=?';params.append(owner)
        if not include_closed: sql+=" AND status NOT IN ('Approved','Cancelled')"
        sql+=' ORDER BY priority, due IS NULL, due, id'
        with self.lock: return [dict(x) for x in self.db.execute(sql,params)]
    def history(self,task,actor,manager=False):
        with self.lock:
            row=self._get(self.db,task)
            if not manager and row['owner']!=actor: raise ValueError('Only the task owner or a manager can see its history.')
            return [dict(x) for x in self.db.execute('SELECT * FROM audit WHERE task_id=? ORDER BY id',(row['id'],))]
    def enqueue(self,key,kind,user=None,task=None):
        with self.tx() as c: c.execute('INSERT OR IGNORE INTO notices(key,kind,user_id,task_id,created_at) VALUES(?,?,?,?,?)',(key,kind,user,task,stamp()))
    def _notice(self,c,key,kind,task=None,user=None):
        c.execute('INSERT OR IGNORE INTO notices(key,kind,user_id,task_id,created_at) VALUES(?,?,?,?,?)',(key,kind,user,task,stamp()))
    def command(self,key,actor,verb,args,manager=False,admin=False,channel=None,expected=None):
        """One transaction: mutation, audit, deduplication and notification queue."""
        with self.tx() as c:
            prev=c.execute('SELECT result FROM processed WHERE key=?',(key,)).fetchone()
            if prev: return prev[0]
            if expected is not None:
                row=self._get(c,args[0]); current=c.execute('SELECT COALESCE(MAX(id),0) FROM audit WHERE task_id=?',(row['id'],)).fetchone()[0]
                if current!=expected: raise ValueError('Task changed since this panel opened. Open /cv-task again.')
            before=c.execute('SELECT COALESCE(MAX(id),0) FROM audit').fetchone()[0]
            if verb=='shared':
                import shared as sh
                result=sh.create(self,c,key,actor,args,manager,admin,channel)
            elif verb=='single_review':
                row=self._get(c,args[0]); url=link(args[1]); ch,root,ts=args[2:]
                if row['shared_id'] or row['owner']!=actor or row['status'] in TERMINAL:raise ValueError('Review no longer matches an active single-editor assignment.')
                if c.execute('SELECT 1 FROM shared_videos WHERE review_channel=? AND review_thread=?',(ch,root)).fetchone():raise ValueError('Thread is already bound to a shared video.')
                bound=c.execute('SELECT * FROM single_review_threads WHERE channel=? AND thread=?',(ch,root)).fetchone()
                if bound and bound['task_id']!=row['id']:raise ValueError(f'Review thread belongs to CV-{bound["task_id"]}, not CV-{row["id"]}. Submit manually or use a new matching thread.')
                other=c.execute('SELECT MAX(CAST(last_review_ts AS REAL)) FROM single_review_threads WHERE task_id=?',(row['id'],)).fetchone()[0]
                if other is not None and not bound:
                    import shared as sh
                    saved=c.execute('SELECT title FROM review_roots WHERE channel=? AND ts=?',(ch,root)).fetchone()
                    if not saved or sh.root_identity(saved[0])!=sh.identity(row['title']):raise ValueError('Additional review thread title does not match this task.')
                    candidates=[t for t in self.rows(actor) if not t.get('shared_id') and sh.identity(t['title'])==sh.identity(row['title'])]
                    if len(candidates)!=1:raise ValueError('Additional review thread matches multiple tasks. Submit manually.')
                event_at=datetime.fromtimestamp(float(ts),timezone.utc)
                decision=c.execute("SELECT MAX(at) FROM audit WHERE task_id=? AND action IN ('assign','submit','approve','revise','reopen','cancel','reassign')",(row['id'],)).fetchone()[0]
                if (other is not None and float(ts)<=other) or (decision and event_at<datetime.fromisoformat(decision)):return 'Older review ignored.'
                # A repeated link must not manufacture a new version, even after revisions.
                seen_url=row['render']==url or any(json.loads(a[0] or '{}').get('render')==url for a in c.execute("SELECT after_json FROM audit WHERE task_id=? AND action='submit'",(row['id'],)))
                result=f'CV-{row["id"]}: review link already registered.' if seen_url else self._command(c,key,actor,'submit',args[:2],manager,admin)
                c.execute('INSERT INTO single_review_threads VALUES(?,?,?,?) ON CONFLICT(channel,thread) DO UPDATE SET last_review_ts=excluded.last_review_ts',(ch,root,row['id'],ts))
            elif verb=='shared_review':
                import shared as sh
                row=self._get(c,args[0]);g,members=sh.group(self,c,row)
                if not g:raise ValueError('Not a shared video.')
                if c.execute('SELECT 1 FROM single_review_threads WHERE channel=? AND thread=?',(args[2],args[3])).fetchone():raise ValueError('Thread is already bound to a single-editor task.')
                result=sh.mutate(self,c,key,actor,'submit',args[:2],manager,admin)
                c.execute('UPDATE shared_videos SET review_channel=?,review_thread=?,last_review_ts=? WHERE id=?',(args[2],args[3],args[4],g['id']))
            elif verb in ('submit','approve','revise','cancel','reopen'):
                import shared as sh
                result=sh.mutate(self,c,key,actor,verb,args,manager,admin)
            elif verb=='bulk':
                if not manager: raise ValueError('Only a manager can assign tasks.')
                if len(args)!=5: raise ValueError('Invalid bulk assignment fields.')
                owner,project,titles,priority,due=args
                owner=uid(owner); project=clean(project,150)
                entries=[clean(t) for t in titles.splitlines() if t.strip()]
                if not 1<=len(entries)<=20: raise ValueError('Enter 1–20 task titles, one per line.')
                resolver=getattr(self,'central_assignment_route',None)
                if resolver and channel==getattr(self,'central_channel',None) and not resolver(owner):
                    raise ValueError('No authorized editor channel. Configure their route first.')
                def identity(t):
                    code=re.match(r'^([A-Z]{2,}\d{3,})\b',t,re.I)
                    return ('code',code.group(1).casefold()) if code else ('title',' '.join(t.casefold().split()))
                existing={identity(r['title']) for r in c.execute("SELECT title FROM tasks WHERE owner=? AND status NOT IN ('Approved','Cancelled')",(owner,))}
                seen=set()
                for i,title in enumerate(entries,1):
                    ident=identity(title)
                    if ident in seen or ident in existing: raise ValueError(f'Line {i}: duplicate or existing open task. Remove it; no tasks created.')
                    seen.add(ident)
                results=[self._command(c,key+':bulk:'+str(i),actor,'assign',[owner,project,title,priority,due],manager,admin) for i,title in enumerate(entries,1)]
                result=f'{len(results)} tasks assigned.\n'+'\n'.join(results)
            else:
                result=self._command(c,key,actor,verb,args,manager,admin)
            group_manager_events=set()
            for event in c.execute('SELECT * FROM audit WHERE id>? AND task_id IS NOT NULL ORDER BY id',(before,)).fetchall():
                n=event['task_id']; action=event['action']
                if action=='assign':
                    target_channel=channel
                    resolver=getattr(self,'central_assignment_route',None)
                    if resolver and channel==getattr(self,'central_channel',None):
                        target_channel=resolver(json.loads(event['after_json'])['owner'])
                        if not target_channel:result+=' No authorized editor channel; configure route, then use /cv-task publish CV-'+str(n)+'.'
                    if target_channel and target_channel!=getattr(self,'central_channel',None) and c.execute('SELECT 1 FROM sync_channels WHERE channel=?',(target_channel,)).fetchone():
                        c.execute('INSERT OR IGNORE INTO task_channels VALUES(?,?)',(n,target_channel))
                if action=='reassign' and getattr(self,'central_assignment_route',None):
                    dest=self.central_assignment_route(json.loads(event['after_json'])['owner'])
                    c.execute('DELETE FROM task_channels WHERE task_id=?',(n,))
                    if dest and dest!=getattr(self,'central_channel',None) and c.execute('SELECT 1 FROM sync_channels WHERE channel=?',(dest,)).fetchone():
                        c.execute('INSERT INTO task_channels VALUES(?,?)',(n,dest))
                    else:result+=' No authorized editor channel; configure route, then publish CV-'+str(n)+'.'
                target=c.execute('SELECT channel FROM task_channels WHERE task_id=?',(n,)).fetchone()
                if target and c.execute('SELECT 1 FROM sync_channels WHERE channel=?',(target[0],)).fetchone():
                    sync_key=key+':sync:'+str(event['id'])
                    c.execute('INSERT INTO sync_payload VALUES(?,?,?,?)',(sync_key,target[0],event['after_json'],action))
                    self._notice(c,sync_key,'channel_sync',n)
                snap=json.loads(event['after_json'] or '{}'); gid=snap.get('shared_id')
                combined=bool(gid and action in ('submit','approve','revise','cancel','reopen'))
                if action!='link_channel' and getattr(self,'management_events',False) and (not combined or (gid,action) not in group_manager_events):
                    self._notice(c,key+':manager:'+str(event['id']),'manager_event',n)
                    if combined:group_manager_events.add((gid,action))

            c.execute('INSERT INTO processed VALUES(?,?)',(key,result))
            return result
    def _command(self,c,key,actor,verb,a,manager,admin,shared=None):
        if verb in ('add','remove'):
            if not admin: raise ValueError('Only the configured administrator can change the reminder allowlist.')
            target=uid(a[0])
            if verb=='add': c.execute('INSERT OR IGNORE INTO allowed VALUES(?,?,?)',(target,actor,stamp()))
            else:
                c.execute('DELETE FROM allowed WHERE user_id=?',(target,))
                c.execute("UPDATE notices SET state='skipped',error='Removed from allowlist' WHERE user_id=? AND state='pending'",(target,))
            self._audit(c,None,actor,'allowlist_'+verb,None,{'user_id':target})
            return f'{target} '+('added to reminders.' if verb=='add' else 'removed from future reminders. Existing task records preserved.')
        if verb=='assign':
            if not manager: raise ValueError('Only a manager can assign tasks.')
            owner=uid(a[0]); project=clean(a[1],150); title=clean(a[2]); priority=a[3].upper(); due=deadline(a[4]); source=link(a[5]) if len(a)>5 and a[5]!='-' else None
            if not shared:
                from shared import identity
                if any(t.get('shared_id') and identity(t['title'])==identity(title) for t in self.rows(owner)):raise ValueError('Editor already has this shared video. Update the existing part.')
            if priority not in PRIORITIES: raise ValueError('Priority must be P0, P1, P2 or P3.')
            old=None
            if len(a)>6 and a[6]!='-':
                old=self._get(c,a[6]);
                if old['owner']!=owner or old['status']!='In Progress': raise ValueError('Pause target must be an In Progress task owned by the same editor.')
                if priority>=old['priority']: raise ValueError('Replacement task must have higher priority than the paused task.')
            ts=stamp(); cur=c.execute('INSERT INTO tasks(title,project,owner,assigned_by,created_at,updated_at,due,priority,status,source,reviewer) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(title,project,owner,actor,ts,ts,due,priority,'Assigned',source,actor)); n=cur.lastrowid
            if shared:c.execute('UPDATE tasks SET shared_id=?,segment=? WHERE id=?',(*shared,n))
            self._audit(c,n,actor,'assign',None,self._get(c,n)); self._notice(c,key+':assign','assignment',n,owner)
            if old:
                c.execute('UPDATE tasks SET status=?,note=?,updated_at=? WHERE id=?',('Paused',f'Interrupted by CV-{n}',ts,old['id'])); self._audit(c,old['id'],actor,'pause',old,self._get(c,old['id']));self._notice(c,key+':pause','change',old['id'],owner)
            return f'CV-{n} assigned to {owner}.'+(f' CV-{old["id"]} paused and retained.' if old else '')
        row=self._get(c,a[0]); n=row['id']; owner=row['owner']
        if not manager and owner!=actor: raise ValueError('Only the task owner or a manager can update this task.')
        if verb in ('approve','revise','cancel','priority','due','reassign','reviewer','reopen','plan','followup') and not manager: raise ValueError('Manager permission required.')
        if row['status'] in TERMINAL and verb!='reopen': raise ValueError('Closed task. A manager must reopen it first.')
        if row['shared_id'] and verb=='reassign':raise ValueError('Shared video: reassigning one part is disabled; cancel and recreate if needed.')
        changes={}
        if verb=='followup':
            value=a[1].strip().lower()
            if value not in ('off','default'):
                try: minutes=int(value)
                except ValueError: raise ValueError('Use minutes (15–480), off, or default.') from None
                if not 15<=minutes<=480: raise ValueError('Use minutes (15–480), off, or default.')
            c.execute('CREATE TABLE IF NOT EXISTS followup_settings(task_id INTEGER PRIMARY KEY REFERENCES tasks(id), minutes INTEGER NOT NULL, changed_at TEXT NOT NULL)')
            if value=='default': c.execute('DELETE FROM followup_settings WHERE task_id=?',(n,))
            else: c.execute('INSERT INTO followup_settings VALUES(?,?,?) ON CONFLICT(task_id) DO UPDATE SET minutes=excluded.minutes,changed_at=excluded.changed_at',(n,0 if value=='off' else minutes,stamp()))
            c.execute("UPDATE notices SET state='skipped',error='Follow-up setting changed' WHERE task_id=? AND kind IN ('followup','escalation') AND state='pending'",(n,))
            self._audit(c,n,actor,'followup_setting',row,row)
            return f'CV-{n}: follow-ups {value if value in ("off","default") else "every "+value+" minutes"}.'
        if verb=='start':
            if row['status'] not in {'Assigned','Paused','Blocked','Revisions Required','In Progress'}: raise ValueError('Task cannot start in its current status.')
            changes={'status':'In Progress','note':''}
        elif verb in ('pause','block'):
            if row['status']=='Ready for Review': raise ValueError('Task is awaiting review; a manager must request revisions first.')
            changes={'status':'Paused' if verb=='pause' else 'Blocked','note':clean(a[1])}
        elif verb=='progress':
            if row['status'] not in {'Assigned','In Progress','Revisions Required','Blocked','Paused'}: raise ValueError('Progress can only be recorded on unfinished work.')
            detail=clean(a[1]); percents=re.findall(r'(?<![\d.])(-?\d+)\s*%',detail)
            if any(not 0<=int(p)<=100 for p in percents): raise ValueError('Progress must be between 0 and 100 percent.')
            changes={'progress_text':detail}
            if row['status']=='Assigned': changes['status']='In Progress'
        elif verb=='submit':
            if row['status'] not in {'Assigned','In Progress','Paused','Blocked','Revisions Required','Ready for Review'}: raise ValueError('Cannot submit in this status.')
            changes={'status':'Ready for Review','render':link(a[1]),'version':row['version']+1,'note':'','progress_text':'Submitted for review'}
        elif verb in ('approve','revise'):
            if row['status']!='Ready for Review': raise ValueError('Only a submitted render can be approved or sent back for revisions.')
            changes={'status':'Approved','approved_at':stamp(),'note':''} if verb=='approve' else {'status':'Revisions Required','note':clean(a[1]),'progress_text':''}
        elif verb=='cancel': changes={'status':'Cancelled','note':clean(a[1])}
        elif verb=='reopen':
            if row['status'] not in TERMINAL: raise ValueError('Only closed tasks can be reopened.')
            changes={'status':'Assigned','approved_at':None,'note':clean(a[1]),'progress_text':''}
        elif verb=='priority':
            if a[1].upper() not in PRIORITIES: raise ValueError('Use P0, P1, P2 or P3.')
            changes={'priority':a[1].upper(),'note':clean(a[2])}
        elif verb=='plan':
            if a[1].upper() not in PRIORITIES: raise ValueError('Use P0, P1, P2 or P3.')
            changes={'priority':a[1].upper(),'due':deadline(a[2]),'note':clean(a[3])}
        elif verb=='due': changes={'due':deadline(a[1])}
        elif verb=='reassign': changes={'owner':uid(a[1]),'status':'Assigned','note':clean(a[2]),'progress_text':''}
        elif verb=='reviewer': changes={'reviewer':uid(a[1])}
        else: raise ValueError('Unknown action. Use /cv-task help.')
        if verb!='progress' and all(row[k]==v for k,v in changes.items()): return f'CV-{n}: {row["status"]} (already up to date).'
        changes['updated_at']=stamp(); c.execute('UPDATE tasks SET '+','.join(k+'=?' for k in changes)+' WHERE id=?',(*changes.values(),n))
        after=self._get(c,n); self._audit(c,n,actor,verb,row,after); self._notice(c,key,'change',n,after['owner'])
        if verb in ('submit','reviewer') and after['status']=='Ready for Review' and after['reviewer'] and after['reviewer']!=after['owner']:
            self._notice(c,key+':reviewer','reviewer',n,after['reviewer'])
        if verb in ('approve','cancel'):
            # Explicitly retain paused tasks; surface a resume reminder instead of silently starting work.
            for other in c.execute("SELECT id FROM tasks WHERE owner=? AND status='Paused'",(owner,)).fetchall(): self._notice(c,key+':resume:'+str(other['id']),'resume',other['id'],owner)
        return f'CV-{n}: {after["status"]}.'
    def synced(self):
        with self.lock: return {r[0] for r in self.db.execute('SELECT channel FROM sync_channels')}
    def sync_toggle(self,channel,enabled,actor,admin=False):
        if not admin: raise ValueError('Admin permission required.')
        if not re.fullmatch(r'[CG][A-Z0-9]+',channel or ''): raise ValueError('Choose a work channel, not a DM.')
        with self.tx() as c:
            if enabled: c.execute('INSERT OR IGNORE INTO sync_channels VALUES(?)',(channel,))
            else:
                c.execute('DELETE FROM sync_channels WHERE channel=?',(channel,))
                c.execute("UPDATE notices SET state='skipped',error='Channel sync disabled' WHERE state='pending' AND key IN (SELECT key FROM sync_payload WHERE channel=?)",(channel,))
            self._audit(c,None,actor,'sync_on' if enabled else 'sync_off',None,{'channel':channel})
    def bind(self,task,channel,actor,admin=False):
        if not admin: raise ValueError('Admin permission required.')
        with self.tx() as c:
            if not c.execute('SELECT 1 FROM sync_channels WHERE channel=?',(channel,)).fetchone(): raise ValueError('Enable sync here first.')
            row=self._get(c,task); n=row['id']
            existing=c.execute('SELECT channel FROM task_channels WHERE task_id=?',(n,)).fetchone()
            if existing and existing[0]!=channel: raise ValueError('Task already linked to another channel; no cross-channel move allowed.')
            c.execute('INSERT OR IGNORE INTO task_channels VALUES(?,?)',(n,channel))
            self._audit(c,n,actor,'link_channel',row,row)
    def revision(self,task):
        with self.lock: return self.db.execute('SELECT COALESCE(MAX(id),0) FROM audit WHERE task_id=?',(task,)).fetchone()[0]
    def sync_message(self,notice):
        with self.lock:
            r=self.db.execute('SELECT * FROM sync_payload WHERE key=?',(notice['key'],)).fetchone()
            if not r or r['channel'] not in self.synced(): return None
            target=self.db.execute('SELECT channel FROM task_channels WHERE task_id=?',(notice['task_id'],)).fetchone()
            if not target or target[0]!=r['channel']: return None
            return r['channel'],json.loads(r['snapshot']),r['action']
    def pending(self):
        with self.lock: return [dict(x) for x in self.db.execute("SELECT * FROM notices WHERE state='pending' ORDER BY created_at,rowid LIMIT 100")]
    def state(self,key,state,error=None):
        with self.tx() as c: c.execute('UPDATE notices SET state=?,error=? WHERE key=?',(state,error,key))
    def recover(self):
        # Slack may have accepted an in-flight message before a process crash. Never blindly resend it.
        with self.tx() as c: c.execute("UPDATE notices SET state='uncertain',error='Interrupted while sending; inspect Slack before retrying' WHERE state='sending'")
    def failures(self):
        with self.lock: return [dict(x) for x in self.db.execute("SELECT * FROM notices WHERE state IN ('uncertain','failed') ORDER BY created_at DESC LIMIT 30")]
