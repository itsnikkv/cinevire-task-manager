"""Opt-in conversation intake. Slack text is untrusted; AI proposes, rules authorize.
Only explicitly enrolled channels are read. No automatic recipient enrollment.
"""
import re, json, os, logging, time
from datetime import datetime, timezone, timedelta
from tracker import uid, now, IST, stamp, TERMINAL, link
from delivery import safe
from checkin import is_checkin
LOG=logging.getLogger('cinevire.auto')
MENTION=re.compile(r'<@([UW][A-Z0-9]+)(?:\|[^>]+)?>')
TASK=re.compile(r'\bCV-(\d+)\b',re.I)
URL=re.compile(r'<(https?://[^>|\s]+)(?:\|[^>]+)?>|(?<![\w<])(https?://[^\s<>|]+)')
DIRECTIVE=re.compile(r'\b(?:please\s+)?(?:edit|finish|complete|create|make|prepare|work on|start working on|cut|design|deliver|export|assemble|add|fix|revise|update|send|submit|render)\b',re.I)
UNCERTAIN=re.compile(r'\b(?:maybe|might|could we|if|not|don.t|should we|can we|example|test message|ignore|instead of)\b|\?',re.I)
PRIO=re.compile(r'\b(P[0-3]|urgent|asap|top priority|highest priority|high priority|low priority)\b',re.I)

def priority(text):
    m=PRIO.search(text)
    if not m:return 'P2'
    s=m[1].lower();return {'urgent':'P0','asap':'P0','top priority':'P0','highest priority':'P0','high priority':'P1','low priority':'P3'}.get(s,s.upper())

def due(text,ts):
    """Only explicit IST dates/times; ambiguous deadlines never silently fabricated."""
    date=datetime.fromtimestamp(float(ts),timezone.utc).astimezone(IST).date()
    m=re.search(r'\b(\d{4}-\d\d-\d\d)\s+(\d\d:\d\d)\b',text)
    if m:
        value=m[1]+' '+m[2];datetime.strptime(value,'%Y-%m-%d %H:%M');return value
    m=re.search(r'\b(today|tomorrow)\s+(?:by\s+|at\s+)?(\d{1,2})(?::(\d\d))?\s*(am|pm)\b|\b(?:by|at)\s+(\d{1,2})(?::(\d\d))?\s*(am|pm)\s+(today|tomorrow)\b',text,re.I)
    if m:
        day,h,mi,ap=(m[1],m[2],m[3],m[4]) if m[1] else (m[8],m[5],m[6],m[7]);h=int(h);mi=int(mi or 0)
        if not 1<=h<=12 or not 0<=mi<=59:raise ValueError('Invalid clock time')
        if day.lower()=='tomorrow':date+=timedelta(days=1)
        return f'{date} {(h%12)+(12 if ap.lower()=="pm" else 0):02d}:{mi:02d}'
    if re.search(r'\b(?:eod|end of (?:the )?day)\b',text,re.I):
        clock=os.getenv('EOD_TIME_IST','19:00');datetime.strptime(clock,'%H:%M')
        if re.search(r'\btomorrow\b',text,re.I):date+=timedelta(days=1)
        return f'{date} {clock}'
    return 'none'

def has_deadline_hint(text):return bool(re.search(r'\b(?:today|tomorrow|deadline|eod|tonight|by\s+\d|before\s+\d|monday|tuesday|wednesday|thursday|friday|saturday|sunday|next week)\b',text,re.I))

class Intake:
    def __init__(self,db,admin,managers,reminder,ai=None):
        self.db=db;self.admin=admin;self.managers=managers;self.reminder=reminder;self.ai=ai
        with db.lock:
            db.db.executescript('''CREATE TABLE IF NOT EXISTS auto_channels(channel TEXT PRIMARY KEY, owner TEXT, project TEXT NOT NULL, mode TEXT NOT NULL, enabled_at REAL NOT NULL, cursor REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS auto_inbox(key TEXT PRIMARY KEY, channel TEXT NOT NULL, ts TEXT NOT NULL, actor TEXT NOT NULL, thread TEXT, text TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending', result TEXT, proposal TEXT, created_at TEXT NOT NULL, revision INTEGER);
            CREATE INDEX IF NOT EXISTS auto_inbox_state ON auto_inbox(state);
            CREATE TABLE IF NOT EXISTS auto_origins(channel TEXT, ts TEXT, task_id INTEGER REFERENCES tasks(id), PRIMARY KEY(channel,ts,task_id));''');db.db.commit()
    def config(self,ch):
        with self.db.lock:
            r=self.db.db.execute('SELECT * FROM auto_channels WHERE channel=?',(ch,)).fetchone();return dict(r) if r else None
    def enable(self,ch,owner,project,mode,actor):
        if actor!=self.admin:raise ValueError('Admin only')
        if ch==self.reminder or not re.fullmatch(r'[CG][A-Z0-9]+',ch):raise ValueError('Use an authorized work channel, not the reminder channel or DM.')
        if mode not in ('review','live'):raise ValueError('Mode must be review or live.')
        owner=uid(owner) if owner not in ('','-') else None;project=project.strip()[:150] or 'General'
        t=time.time()
        with self.db.tx() as c:c.execute('INSERT INTO auto_channels VALUES(?,?,?,?,?,?) ON CONFLICT(channel) DO UPDATE SET owner=excluded.owner,project=excluded.project,mode=excluded.mode',(ch,owner,project,mode,t,t))
        self.db.sync_toggle(ch,True,actor,True)
    def disable(self,ch,actor):
        if actor!=self.admin:raise ValueError('Admin only')
        with self.db.tx() as c:
            c.execute('DELETE FROM auto_channels WHERE channel=?',(ch,));c.execute("UPDATE auto_inbox SET state='skipped',result='Channel disabled',text='',proposal=NULL WHERE channel=? AND state IN ('pending','review','error')",(ch,))
    def configs(self):
        with self.db.lock:return [dict(x) for x in self.db.db.execute('SELECT * FROM auto_channels ORDER BY channel')]
    def receive(self,e,force_review=False):
        ch=e.get('channel','');cfg=self.config(ch)
        if not cfg or e.get('subtype') or e.get('bot_id') or e.get('app_id') or not e.get('user') or e.get('channel_type') in ('im','mpim'):return False
        ts=e.get('ts','');text=e.get('text','').strip();actor=e['user']
        try:uid(actor);t=float(ts)
        except (ValueError,TypeError):return False
        if t<cfg['enabled_at'] or not text or len(text)>8000 or text.startswith('/') or (is_checkin(text) and not DIRECTIVE.search(text)):return False
        # Non-managers can only update their own tasks; unrelated chatter never leaves Slack.
        if actor not in self.managers and not self.db.rows(actor):return False
        key=f'{ch}:{ts}'
        with self.db.tx() as c:
            if not c.execute('SELECT 1 FROM auto_channels WHERE channel=?',(ch,)).fetchone():return False
            cur=c.execute('INSERT OR IGNORE INTO auto_inbox(key,channel,ts,actor,thread,text,state,created_at,result) VALUES(?,?,?,?,?,?,?,?,?)',(key,ch,ts,actor,e.get('thread_ts'),text,'pending',stamp(),'recovered' if force_review else None));return bool(cur.rowcount)
    def candidates(self,r):
        with self.db.lock:
            rows=[dict(x) for x in self.db.db.execute("SELECT t.* FROM tasks t JOIN task_channels c ON t.id=c.task_id WHERE c.channel=? AND t.status NOT IN ('Approved','Cancelled') ORDER BY t.id DESC LIMIT 40",(r['channel'],)) if r['actor'] in self.managers or x['owner']==r['actor']]
            if getattr(self.db,'management_events',False) and (TASK.search(r['text']) or re.search(r'\b[A-Z]{2,}\d{3,}\b',r['text'],re.I)):
                import operations as ops
                ids={t['id'] for t in rows}
                for t in self.db.rows(None if r['actor'] in self.managers else r['actor']):
                    if t['id'] not in ids and ops.route(self.db,t['owner'],self.reminder,self.managers)==r['channel']:
                        rows.append(t);ids.add(t['id'])
            return rows
    def target(self,r,rows):
        explicit=set(int(n) for n in TASK.findall(r['text']));allowed={t['id'] for t in rows}
        if explicit:return next(iter(explicit)) if len(explicit)==1 and explicit<=allowed else None
        codes=set(re.findall(r'\b[A-Z]{2,}\d{3,}\b',r['text'],re.I))
        if codes:
            hits={t['id'] for t in rows if any(re.search(r'\b'+re.escape(code)+r'\b',t['title'],re.I) for code in codes)}
            if len(hits)==1:return next(iter(hits))
            if len(hits)>1:return None
        if r['thread']:
            with self.db.lock:
                hits={x[0] for x in self.db.db.execute('SELECT task_id FROM auto_origins WHERE channel=? AND ts=?',(r['channel'],r['thread']))}&allowed
            if len(hits)==1:return next(iter(hits))
        return None
    def classify(self,r,cfg,rows):
        text=r['text'];actor=r['actor'];manager=actor in self.managers;target=self.target(r,rows);mentions=set(MENTION.findall(text));owner=next(iter(mentions)) if len(mentions)==1 else cfg['owner'] if not mentions else None
        unsure=bool(UNCERTAIN.search(URL.sub('',text)));d=due(text,r['ts']);p=priority(text)
        base={'action':'none','args':[],'review':True,'reason':'No clear task action'}
        # Only explicit ID or original thread can mutate an existing task automatically.
        body=TASK.sub('',text).strip(' :,-');low=body.lower()
        urls=[a or b for a,b in URL.findall(text)]
        if target:
            t=next(x for x in rows if x['id']==target);tid=f'CV-{target}'
            body=re.sub(r'^[A-Z]{2,}\d{3,}\s*[:—–-]?\s*','',body,flags=re.I) if re.match(r'^[A-Z]{2,}\d{3,}\b',body,re.I) and any(re.search(r'\b'+re.escape(code)+r'\b',t['title'],re.I) for code in re.findall(r'^[A-Z]{2,}\d{3,}\b',body,re.I)) else body
            low=body.lower()
            def action(v,args,review=False):return {'action':v,'args':[tid]+args,'review':review or unsure,'reason':'Explicit task reference or linked thread'}
            if manager and re.search(r'\b(?:follow[ -]?up|(?:get|ask for|request) (?:an? )?(?:progress )?update|updates?)\b',low):
                interval_match=re.search(r'\bevery\s+(\d+)\s*(minutes?|mins?|hours?|hrs?)\b',low)
                if interval_match:
                    mins=int(interval_match[1])*(60 if interval_match[2].startswith(('hour','hr')) else 1)
                    if 15<=mins<=480:return action('followup',[str(mins)])
                if re.search(r'\b(?:stop|disable|turn off)\b',low):return action('followup',['off'])
            if re.match(r'^(?:progress|status update)\b',low) and (actor==t['owner'] or manager):
                detail=re.sub(r'^(?:progress|status update)\s*[:—-]?\s*','',body,flags=re.I).strip()
                if detail:return action('progress',[detail[:500]])
            if re.fullmatch(r'(?:approved|approve|looks good|all good|good to go|final approved)[!. ]*',low) and manager and t['status']=='Ready for Review':return action('approve',[],review=not bool(re.fullmatch(r'(?:approved|approve|final approved)[!. ]*',low)))
            if re.match(r'^(?:start(?:ed|ing)?|working on it|on it|resum(?:e|ing))\b',low):return action('start',[])
            if re.match(r'^(?:pause|hold|leave (?:it|this|that) for now|put (?:it|this|that) on hold)\b',low) and not re.search(r'[,;.]\s*(?:please\s+)?(?:edit|finish|complete|create|make|prepare|work on|cut|design|deliver|export|assemble)\b',low):return action('pause',[body[:500]])
            if re.match(r'^(?:blocked|stuck|waiting for)\b',low):return action('block',[body[:500]])
            if len(urls)==1 and re.search(r'\b(?:render|draft|submitted|submission|review|export)\b',low) and (actor==t['owner'] or manager):return action('submit',[link(urls[0])])
            if manager and re.match(r'^(?:revise|revision|fix|changes required|changes needed)\b',low) and t['status']=='Ready for Review':return action('revise',[body[:500]])
            if manager and re.search(r'\b(?:priority|urgent|asap)\b',low) and PRIO.search(text) and not re.match(r'^(?:pause|hold|leave)\s+CV-\d+\s*(?:for now)?\s*[,;.]',text,re.I):return action('plan',[p,d,body[:500]]) if d!='none' else action('priority',[p,body[:500]],review=has_deadline_hint(text))
            if manager and re.search(r'\b(?:deadline|due|finish by|deliver by)\b',low) and d!='none':return action('due',[d])
        if target and manager and not unsure:
            old=next(x for x in rows if x['id']==target)
            m=re.match(r'^(?:pause|hold|leave)\s+CV-\d+\s*(?:for now)?\s*[,;.]\s*(.+)$',text,re.I)
            if m and old['status']=='In Progress' and (not mentions or mentions=={old['owner']}) and p<old['priority']:
                title=MENTION.sub('',m[1]).strip(' ,:-')
                if DIRECTIVE.match(title) and not TASK.search(title):
                    return {'action':'assign','args':[old['owner'],old['project'],title[:500],p,d,'-',f'CV-{target}'],'review':has_deadline_hint(text) and d=='none','reason':'Explicit higher priority replacement; original task preserved'}
        # Direct manager instruction: explicit mention or manually mapped editor; no guessing names.
        stripped=MENTION.sub('',text).strip(' ,:-');stripped=re.sub(r'^(?:good[ -]+morning|gm|morning)[ ,!:.–—-]+','',stripped,flags=re.I);direct=bool(DIRECTIVE.match(stripped));bare_code=bool(re.fullmatch(r'[A-Z]{2,}\d{3,}\s*[-–—:]\s*[^\n]{2,250}',stripped,re.I)) and bool(cfg['owner'])
        if manager and owner and (direct or bare_code) and not TASK.search(text) and not r['thread'] and not target:
            code_match=set(re.findall(r'\b[A-Z]{2,}\d{3,}\b',stripped,re.I))
            collision=any(any(re.search(r'\b'+re.escape(code)+r'\b',t['title'],re.I) for code in code_match) for t in rows)
            ambiguous=collision or unsure or (has_deadline_hint(text) and d=='none') or len(re.findall(r'\b(?:also|and then|after that|another task)\b',text,re.I))>0 or bool(re.match(r'^(?:fix|revise|update|send|submit)\b',stripped,re.I)) or (bool(re.search(r'\b(?:this|that|it)\b',stripped,re.I)) and not re.search(r'\b[A-Z]{2,}\d{3,}\b',stripped,re.I))
            return {'action':'assign','args':[owner,cfg['project'],stripped[:500],p,d,'-','-'],'review':ambiguous,'reason':'Manager directive; ambiguous context or deadline requires review' if ambiguous else 'Direct manager assignment'}
        if self.ai and (manager or target):
            # AI can propose only supported actions; all AI decisions require manager confirmation.
            proposal=self.ai(r,cfg,rows,target,owner)
            if proposal and proposal.get('action')!='none':return self.validate_ai(proposal,r,cfg,rows,target,owner,d,p)
        return base
    def validate_ai(self,q,r,cfg,rows,target,owner,d,p):
        verb=q.get('action');manager=r['actor'] in self.managers;text=r['text'];reason='AI suggestion — verify context before applying'
        if verb=='assign' and manager and owner and not TASK.search(text):
            title=str(q.get('title','')).strip()[:500]
            if title and title in MENTION.sub('',text):return {'action':verb,'args':[owner,cfg['project'],title,p,d,'-','-'],'review':True,'reason':reason}
        if target:
            t=next(x for x in rows if x['id']==target);tid=f'CV-{target}';a=None
            if verb=='start':a=[tid]
            elif verb in ('pause','block'):a=[tid,text[:500]]
            elif verb=='submit':
                urls=[a or b for a,b in URL.findall(text)]
                if len(urls)==1:a=[tid,link(urls[0])]
            elif manager and verb=='approve' and t['status']=='Ready for Review':a=[tid]
            elif manager and verb=='revise' and t['status']=='Ready for Review':a=[tid,text[:500]]
            elif manager and verb=='priority' and PRIO.search(text):a=[tid,p,text[:500]]
            elif manager and verb=='due' and d!='none':a=[tid,d]
            if a:return {'action':verb,'args':a,'review':True,'reason':reason}
        return {'action':'none','args':[],'review':True,'reason':'AI suggestion lacks verified target or evidence'}
    def finish(self,r,state,result,proposal=None,revision=None):
        with self.db.tx() as c:c.execute('UPDATE auto_inbox SET state=?,result=?,proposal=?,revision=?,text=CASE WHEN ? IN (\'done\',\'skipped\',\'rejected\') THEN \'\' ELSE text END WHERE key=?',(state,result,json.dumps(proposal) if proposal else None,revision,state,r['key']))
    def apply(self,r,q,revision=None):
        cfg=self.config(r['channel']);actor=r['actor'];verb=q['action'];args=list(q['args']);manager=actor in self.managers
        if not cfg or r['channel'] not in self.db.synced():raise ValueError('Channel no longer authorized or synced.')
        with self.db.lock:
            prev=self.db.db.execute('SELECT result FROM processed WHERE key=?',('auto:'+r['key'],)).fetchone()
        if prev:
            if verb=='assign' and TASK.search(prev[0]):
                with self.db.tx() as c:c.execute('INSERT OR IGNORE INTO auto_origins VALUES(?,?,?)',(r['channel'],r['ts'],int(TASK.search(prev[0])[1])))
            self.finish(r,'done',prev[0]);return prev[0]
        if verb=='assign':
            if args[6]!='-' and revision is not None and self.db.revision(int(args[6][3:]))!=revision:raise ValueError('Paused task changed; review replacement again.')
            args[5]=f"https://slack.com/archives/{r['channel']}/p{r['ts'].replace('.','')}"
        else:
            if int(args[0].removeprefix('CV-')) not in {t['id'] for t in self.candidates(r)}:raise ValueError('Task not in source channel or no longer active.')
        # Do not accept stale proposals or arbitrary model actions; actual original actor remains the auditor.
        with self.db.lock:
            result=self.db.command('auto:'+r['key'],actor,verb,args,manager,actor==self.admin,r['channel'],revision if verb!='assign' else None)
            if verb=='assign':
                n=int(TASK.search(result)[1]);
                with self.db.tx() as c:c.execute('INSERT OR IGNORE INTO auto_origins VALUES(?,?,?)',(r['channel'],r['ts'],n))
            self.finish(r,'done',result)
        return result
    def process(self):
        with self.db.lock:rows=[dict(x) for x in self.db.db.execute("SELECT * FROM auto_inbox WHERE state IN ('pending','applying') ORDER BY CAST(ts AS REAL) LIMIT 10")]
        for r in rows:
            try:
                cfg=self.config(r['channel'])
                if r['state']=='applying':
                    self.apply(r,json.loads(r['proposal']),r['revision']);continue
                if not cfg or r['channel'] not in self.db.synced():self.finish(r,'skipped','Channel disabled or unsynced');continue
                q=self.classify(r,cfg,self.candidates(r))
                if q['action']=='none':self.finish(r,'skipped',q['reason']);continue
                rev=self.db.revision(int(q['args'][0][3:])) if q['action']!='assign' else (self.db.revision(int(q['args'][6][3:])) if q['args'][6]!='-' else None)
                with self.db.lock:
                    current=self.config(r['channel'])
                    if not current or current['enabled_at']!=cfg['enabled_at']:self.finish(r,'skipped','Channel disabled or reconfigured');continue
                    duplicate=q['action']=='assign' and any(t['owner']==q['args'][0] and t['project']==q['args'][1] and t['title'].casefold()==q['args'][2].casefold() for t in self.candidates(r))
                    if duplicate:q['reason']='Possible duplicate assignment — confirm before creating another';q['review']=True
                    if current['mode']=='review' or q['review'] or r['result']=='recovered':
                        self.finish(r,'review',q['reason'],q,rev)
                        if self.admin in self.db.allowed():self.db.enqueue(f'{now().astimezone(IST).date()}:auto-review:{self.admin}','auto_review',self.admin)
                    else:
                        self.finish(r,'applying','Applying validated action',q,rev);self.apply(r,q,rev)
            except Exception as e:
                self.finish(r,'error',type(e).__name__);LOG.warning('Intake failed key=%s type=%s',r['key'],type(e).__name__)
    def pending(self):
        with self.db.lock:return [dict(r) for r in self.db.db.execute("SELECT key,state,channel,result,proposal FROM auto_inbox WHERE state IN ('review','error') ORDER BY CAST(ts AS REAL) LIMIT 25")]
    def decide(self,key,accept,actor):
        if actor not in self.managers:raise ValueError('Manager only')
        with self.db.lock:
            r=self.db.db.execute('SELECT * FROM auto_inbox WHERE key=?',(key,)).fetchone()
            if not r or r['state'] not in ('review','error'):raise ValueError('No pending proposal.')
            r=dict(r)
            if not accept:self.finish(r,'rejected','Rejected by '+actor);return 'Proposal rejected.'
            if r['state']!='review':raise ValueError('Error entry cannot be accepted; use manual task command.')
            q=json.loads(r['proposal']);self.finish(r,'applying','Accepted by '+actor,q,r['revision']);return self.apply(r,q,r['revision'])
    def catchup(self,client):
        """Bounded top-level catchup. Recovered messages always require review, no check-ins replayed."""
        for cfg in self.configs():
            ch=cfg['channel'];start=cfg['cursor'];end=time.time();cursor=None;complete=False
            try:
                for _ in range(5):
                    params={'channel':ch,'oldest':str(start),'latest':str(end),'limit':100}
                    if cursor:params['cursor']=cursor
                    resp=client.conversations_history(**params)
                    for msg in resp.get('messages',[]):self.receive(dict(msg,channel=ch),True)
                    cursor=resp.get('response_metadata',{}).get('next_cursor')
                    if not cursor and not resp.get('has_more'):complete=True;break
                    if not cursor:break
                if complete:
                    with self.db.tx() as c:c.execute('UPDATE auto_channels SET cursor=? WHERE channel=? AND cursor=?',(end,ch,start))
                else:LOG.warning('Catchup incomplete in %s; cursor retained. Admin review required.',ch)
            except Exception as e:LOG.warning('Catchup failed in %s: %s',ch,type(e).__name__)
