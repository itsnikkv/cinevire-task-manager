"""Project session ledger and guarded live task synchronization.
Slack timestamps define sessions. History imports and corrections never rewrite task state.
"""
import re, json, os
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone, timedelta
from tracker import IST, now, stamp, uid
from delivery import safe, chunks, person, short_title

LINE=re.compile(r'^\s*(?:[🟢🔴●🔵🟩🟥]|:[a-z0-9_+-]+:|\ufe0f|\s)*(Entering|Exiting)\s+(.+?)\s*$',re.I)
CODE=re.compile(r'(?<![A-Z0-9])[A-Z]{2,}\d{3,}(?![A-Z0-9])',re.I)
VERSION=re.compile(r'^v(\d+)\s*[_ -]+',re.I)

def micros(s):
    try:
        d=Decimal(str(s)); n=int(d*1000000)
        if not d.is_finite() or n<=0 or n>253402300799000000:raise ValueError('bad timestamp')
        return n
    except (InvalidOperation,TypeError,ValueError,OverflowError):raise ValueError('bad timestamp') from None

def date(n):return datetime.fromtimestamp(n/1000000,timezone.utc)
def us(dt):return int(dt.timestamp()*1000000)
def ts_label(n):return date(n).astimezone(IST).strftime('%d %b %Y, %H:%M IST')
def duration(n):
    mins=max(0,n)//60000000;return f'{mins//60}h {mins%60:02d}m'

def normalized(s):return ' '.join(re.findall(r'\w+',s.casefold().replace('_',' ')))
def parts(label):
    m=VERSION.match(label);v=int(m[1]) if m else None
    title=label[m.end():] if m else label
    title=re.sub(r'_(?:[A-Z]{2,3}|Combined)$','',title,flags=re.I).strip()
    # preserve version as a part of the key, even when task code is unchanged
    return v,normalized(title),title

def parse(text):
    if not isinstance(text,str) or len(text)>16000:return []
    out=[]
    for i,line in enumerate(text.splitlines()):
        m=LINE.match(line)
        if m:
            label=m[2].strip()
            if 1<=len(label)<=500 and normalized(label):out.append({'i':i,'action':m[1].lower(),'label':label})
    return out

def init(db,task_sync=False):
    db.worklog_task_sync=task_sync
    with db.tx() as c:
        c.execute('CREATE TABLE IF NOT EXISTS worklog_messages(channel TEXT, ts INTEGER, revision INTEGER NOT NULL, actor TEXT NOT NULL, lines TEXT NOT NULL, PRIMARY KEY(channel,ts))')
        c.execute('CREATE INDEX IF NOT EXISTS worklog_actor ON worklog_messages(channel,actor,ts)')
        c.execute('CREATE TABLE IF NOT EXISTS worklog_alerts(key TEXT PRIMARY KEY, body TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS worklog_settings(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS worklog_task_links(channel TEXT,actor TEXT,started INTEGER,label_key TEXT,task_id INTEGER NOT NULL REFERENCES tasks(id),PRIMARY KEY(channel,actor,started,label_key))')

def set_channel(db,ch):
    if ch!='-' and not re.fullmatch(r'[CG][A-Z0-9]+',ch):raise ValueError('Invalid status channel ID.')
    with db.tx() as c:c.execute("INSERT INTO worklog_settings VALUES('channel',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(ch,))

def get_channel(db,default):
    with db.lock:r=db.db.execute("SELECT value FROM worklog_settings WHERE key='channel'").fetchone()
    return r[0] if r else default

def match_task(db,actor,label):
    v,n,title=parts(label); codes=set(x.upper() for x in CODE.findall(title))
    candidates=db.rows(actor,include_closed=True)
    if len(codes)==1:
        hits=[t for t in candidates if codes & set(x.upper() for x in CODE.findall(t['title']))]
    elif not codes:
        hits=[t for t in candidates if n in {parts(t['title'])[1],normalized(t['project']+' '+t['title'])}]
    else:hits=[]
    return ('CV-'+str(hits[0]['id'])) if len(hits)==1 else ('ambiguous' if len(hits)>1 else 'unlinked')

def match_at(db,actor,label,t):
    """Resolve using the task snapshots at session start, not today's assignee.
    Ambiguous, closed, or not-yet-assigned tasks are never guessed.
    """
    _,n,title=parts(label); codes={x.upper() for x in CODE.findall(title)}
    with db.lock:
        rows=db.db.execute("""SELECT a.after_json FROM audit a JOIN
            (SELECT task_id,MAX(id) AS id FROM audit WHERE task_id IS NOT NULL AND at<=? GROUP BY task_id) b
            ON a.id=b.id WHERE a.after_json IS NOT NULL""",(stamp(date(t)),)).fetchall()
    candidates=[json.loads(r[0]) for r in rows]
    candidates=[x for x in candidates if x.get('owner')==actor and x.get('status') not in ('Approved','Cancelled') and x.get('created_at','')<=stamp(date(t))]
    if len(codes)==1:
        hits=[x for x in candidates if codes & {k.upper() for k in CODE.findall(x['title'])}]
    elif not codes:
        hits=[x for x in candidates if n in {parts(x['title'])[1],normalized(x['project']+' '+x['title'])}]
    else:hits=[]
    return hits[0]['id'] if len(hits)==1 else ('ambiguous' if len(hits)>1 else None)

def session_match(db,ch,actor,label,start,pin=False):
    version,n,_=parts(label);key=json.dumps([version,n],ensure_ascii=False)
    with db.lock:
        r=db.db.execute('SELECT task_id FROM worklog_task_links WHERE channel=? AND actor=? AND started=? AND label_key=?',(ch,actor,start,key)).fetchone()
        if r:return r[0]
        found=match_at(db,actor,label,start)
        if pin and isinstance(found,int):
            db.db.execute('INSERT OR IGNORE INTO worklog_task_links VALUES(?,?,?,?,?)',(ch,actor,start,key,found))
        return found

def task_metrics(db,t,dt=None,ch=None):
    """Closed recorded time is unioned per task; open elapsed is separate and unverified."""
    if not getattr(db,'worklog_task_sync',False):return None
    if ch is None:ch=getattr(db,'worklog_active_channel',lambda:'-')()
    if ch=='-':return None
    dt=dt or now();hi=us(dt);ss,_=sessions(db,ch)
    own=[x for x in ss if x['start']<=hi and session_match(db,ch,x['actor'],x['label'],x['start'])==t['id']]
    if not own:return None
    closed=sum(coverage([(x['start'],min(x['end'],hi)) for x in own if x['end'] is not None and x['actor']==actor]) for actor in {x['actor'] for x in own})
    # After reassignment, only the current owner's open sessions represent current activity.
    opened=[x for x in own if x['end'] is None and x['actor']==t['owner']]
    active=max(opened,key=lambda x:x['start']) if opened else None
    return {'closed':closed,'open_start':active['start'] if active else None,'elapsed':hi-active['start'] if active else 0,'open_count':len(opened)}

def task_time_line(db,t,dt=None,ch=None):
    m=task_metrics(db,t,dt,ch)
    if not m:return ''
    text='Logged '+duration(m['closed'])
    if m['open_start'] is not None:
        start=date(m['open_start']).astimezone(IST).strftime('%d %b, %I:%M %p').replace(' 0',' ')
        text+=' · Open since '+start+' ('+duration(m['elapsed'])+' elapsed)'
        if m['elapsed']>=12*3600000000:text+=' ⚠ verify missing exit'
        if m['open_count']>1:text+=' ⚠ overlapping sessions'
    return text

def live_task_event(db,c,ch,e,ss,events,eligible):
    """Mutate only a fresh, latest, unambiguous session event, inside receive's transaction."""
    actor=e['actor'];start=e['start'];end=e['end'];enter=e['action']=='entering'
    linked=session_match(db,ch,actor,e['label'],start if start is not None else e['ts'],pin=eligible and enter and start is not None)
    fallback='Ambiguous assignment' if linked=='ambiguous' else 'No matching assignment'
    t=db.get(linked) if isinstance(linked,int) else None
    title=short_title(t) if t else safe(parts(e['label'])[2])
    version=parts(e['label'])[0];v=f' · V{version}' if version is not None else ''
    clock=date(e['ts']).astimezone(IST).strftime('%I:%M %p').lstrip('0')
    detail=f"{person(actor)} · {'Entered' if enter else 'Exited'} {clock}{v}"
    if end is not None:detail+=' · '+duration(end-start)
    flags=[]
    if e['flag']:flags.append(e['flag'])
    if not t:flags.append(fallback)
    elif t['owner']!=actor:flags.append('Task reassigned; state unchanged')
    elif not eligible:flags.append('Historical/corrected event; state unchanged')
    elif (enter and start is not None) or (not enter and end is not None):
        status=t['status'];after=None
        # A delayed event must not undo a later manual/lifecycle decision.
        later=c.execute("SELECT 1 FROM audit WHERE task_id=? AND at>? AND action IN ('start','pause','block','submit','approve','revise','cancel','reopen','reassign','worklog_start','worklog_pause') LIMIT 1",(t['id'],stamp(date(e['ts'])))).fetchone()
        # Do not pause if another session on the same task is still open (e.g. version switch).
        same_open=any(x['end'] is None and x['actor']==actor and session_match(db,ch,actor,x['label'],x['start'])==t['id'] for x in ss)
        if later:flags.append('Newer task decision; state unchanged')
        elif enter and status in ('Assigned','Paused','In Progress','Revisions Required'):
            after='In Progress'
        elif not enter and status=='In Progress' and not same_open:after='Paused'
        elif status in ('Blocked','Ready for Review','Approved','Cancelled'):flags.append(status+' preserved')
        if after:
            action='worklog_start' if enter else 'worklog_pause'
            # Keep progress, ETA, manager notes, render and deadline intact. Reset follow-up on real new session.
            c.execute('UPDATE tasks SET status=?,updated_at=? WHERE id=?',(after,stamp(),t['id']))
            new=db._get(c,t['id']);db._audit(c,t['id'],actor,action,t,new)
            c.execute('UPDATE audit SET at=? WHERE id=last_insert_rowid()',(stamp(date(e['ts'])),))
            c.execute("UPDATE notices SET state='skipped',error='Work session changed' WHERE task_id=? AND kind IN ('followup','escalation') AND state='pending'",(t['id'],))
            detail+=' · '+('In Progress' if enter else 'Paused')
            # No duplicate manager_event or reminder; the compact worklog alert is the manager notification.
            target=c.execute('SELECT channel FROM task_channels WHERE task_id=?',(t['id'],)).fetchone()
            resolver=getattr(db,'central_assignment_route',None)
            if target and resolver and resolver(actor)==target[0] and target[0] in db.synced():
                key=f"worklog-sync:{ch}:{e['ts']}:{e['i']}:{t['id']}"
                c.execute('INSERT OR IGNORE INTO sync_payload VALUES(?,?,?,?)',(key,target[0],json.dumps(dict(new)),action))
                db._notice(c,key,'channel_sync',t['id'])
        if enter and start is not None:
            urgent=[x for x in db.rows(actor) if x['priority']=='P0' and x['id']!=t['id'] and x['status'] in ('Assigned','In Progress','Paused','Revisions Required','Blocked')]
            if t['priority']!='P0' and urgent:
                flags.append('Urgent pending: '+', '.join(f"CV-{x['id']} {short_title(x)}" for x in urgent[:3])+(f' +{len(urgent)-3} more' if len(urgent)>3 else ''))
    if not t and eligible and enter and start is not None:
        urgent=[x for x in db.rows(actor) if x['priority']=='P0' and x['status'] not in ('Ready for Review',)]
        if urgent:flags.append('Urgent pending: '+', '.join(f"CV-{x['id']} {short_title(x)}" for x in urgent[:3]))
    return f"{'🟢' if enter else '🔴'} *{title}*"+(f' · CV-{t["id"]}' if t else '')+'\n'+detail+('\n⚠ '+'; '.join(flags) if flags else '')

def sessions(db,ch,actor=None):
    """Replay current message revisions in chronological order; never invent a missing exit."""
    with db.lock:
        rows=db.db.execute('SELECT * FROM worklog_messages WHERE channel=?'+(' AND actor=?' if actor else '')+' ORDER BY ts',(ch,actor) if actor else (ch,)).fetchall()
    opened={};completed=[];events=[]
    for r in rows:
        u=r['actor'];t=r['ts']
        for line in json.loads(r['lines']):
            label=line['label'];v,n,_=parts(label);key=(u,v,n)
            e={**line,'actor':u,'ts':t,'start':None,'end':None,'flag':''}
            if line['action']=='entering':
                if key in opened:e['flag']='duplicate entry; original start retained'
                else:
                    if any(k[0]==u for k in opened):e['flag']='overlapping session; previous session still open'
                    s={'actor':u,'label':label,'start':t,'end':None,'key':key};opened[key]=s;e['start']=t
            elif key in opened:
                s=opened.pop(key);s['end']=t;completed.append(s);e.update(start=s['start'],end=t)
            else:e['flag']='no matching entry; duration unknown'
            events.append(e)
    return completed+list(opened.values()),events

def event_summary(db,e):
    label=safe(e['label']);link=match_task(db,e['actor'],e['label'])
    detail=f"{'🟢 Entering' if e['action']=='entering' else '🔴 Exiting'} {label} | {link}"
    if e['end'] is not None:detail+=' | session '+duration(e['end']-e['start'])
    if e['flag']:detail+=' | ⚠ '+e['flag']
    return detail

def notice(c,key,body):
    c.execute('INSERT OR IGNORE INTO worklog_alerts VALUES(?,?)',(key,body))
    c.execute('INSERT OR IGNORE INTO notices(key,kind,created_at) VALUES(?,?,?)',(key,'worklog_event',stamp()))

def receive(db,ch,event,quiet=False):
    if event.get('channel')!=ch or event.get('channel_type') in ('im','mpim'):return False
    sub=event.get('subtype'); msg=event
    if sub=='message_changed':msg=event.get('message') or {}
    elif sub=='message_deleted':msg=event.get('previous_message') or {};msg={**msg,'ts':event.get('deleted_ts') or msg.get('ts'),'text':''}
    elif sub not in (None,''):return False
    if msg.get('bot_id') or msg.get('app_id') or msg.get('subtype') or msg.get('thread_ts') and msg.get('thread_ts')!=msg.get('ts'):return False
    try:
        t=micros(msg.get('ts')); rev=micros((msg.get('edited') or {}).get('ts') or event.get('event_ts') or msg.get('ts')) if sub=='message_changed' else micros(event.get('event_ts') or msg.get('ts')) if sub=='message_deleted' else micros((msg.get('edited') or {}).get('ts') or msg.get('ts'))
    except ValueError:return False
    lines=parse(msg.get('text',''))
    with db.tx() as c:
        old=c.execute('SELECT * FROM worklog_messages WHERE channel=? AND ts=?',(ch,t)).fetchone()
        if old and rev<=old['revision']:return False
        actor=msg.get('user') or (old['actor'] if old else None)
        try:uid(actor or '')
        except ValueError:return False
        if old and actor!=old['actor']:return False
        # Remember deletions of known human messages, even if an earlier create event arrives later.
        if not lines and not old and sub!='message_deleted':return False
        payload=json.dumps(lines,ensure_ascii=False)
        c.execute('INSERT INTO worklog_messages VALUES(?,?,?,?,?) ON CONFLICT(channel,ts) DO UPDATE SET revision=excluded.revision,lines=excluded.lines',(ch,t,rev,actor,payload))
        if quiet or (old and old['lines']==payload) or (not old and not lines):return True
        ss,events=sessions(db,ch,actor)
        matched=[e for e in events if e['ts']==t]
        if getattr(db,'worklog_task_sync',False):
            age=us(now())-t
            fresh=not old and not sub and -60_000_000<=age<=900_000_000 and not any(e['ts']>t for e in events) and not msg.get('edited')
            body='\n'.join(live_task_event(db,c,ch,e,ss,events,fresh) for e in matched) if matched else 'Status entry removed; recorded time recalculated.'
            if old or sub or not fresh:body+='\n⚠ History recalculated only; verify current task status.'
            body+=f'\n<https://slack.com/archives/{ch}/p{t}|Status update>'
        else:
            heading='*Work log corrected*' if old or sub in ('message_changed','message_deleted') else '*Work log update*'
            body=f'{heading} | {safe(actor)} | {ts_label(t)}\nSource: <https://slack.com/archives/{ch}/p{t}|status message>'
            body+='\n'+'\n'.join(event_summary(db,e) for e in matched) if matched else '\nPrevious entry removed; session history recalculated.'
            current=[s for s in ss if s['end'] is None]
            body+='\nOpen sessions: '+str(len(current))
            if old or sub:body+=' | Earlier session durations may have changed. See `/cv-task worklog today` or `week`.'
        for i,page in enumerate(chunks('',body.splitlines())):notice(c,f'worklog:{ch}:{t}:{rev}:{i}',page.strip())
    return True

def coverage(intervals):
    total=0;end=None
    for a,b in sorted(intervals):
        if b<=a:continue
        if end is None or a>=end:total+=b-a;end=b
        elif b>end:total+=b-end;end=b
    return total

def report(db,ch,period,dt=None):
    dt=dt or now();d=dt.astimezone(IST);start=d.replace(hour=0,minute=0,second=0,microsecond=0)
    if period=='week':start-=timedelta(days=d.weekday())
    lo,hi=us(start),us(dt);ss,ev=sessions(db,ch);users=sorted({s['actor'] for s in ss if s['start']<=hi and (s['end'] is None or s['end']>=lo)}|{e['actor'] for e in ev if lo<=e['ts']<=hi})
    items=[]
    for u in users:
        own=[s for s in ss if s['actor']==u and s['start']<=hi and (s['end'] is None or s['end']>=lo)]
        finished=[s for s in own if s['end'] is not None];ongoing=[s for s in own if s['end'] is None];flags=[e for e in ev if e['actor']==u and e['flag'] and lo<=e['ts']<=hi]
        total=coverage([(max(s['start'],lo),min(s['end'],hi)) for s in finished])
        items.append(f'*{safe(u)}* | Closed recorded time: {duration(total)} (overlap counted once) | Open {len(ongoing)} | Flags {len(flags)}')
        for s in own:
            state=duration(max(0,min(s['end'],hi)-max(s['start'],lo))) if s['end'] is not None else 'OPEN — '+duration(hi-s['start'])+' elapsed, unverified'
            linked=session_match(db,ch,u,s['label'],s['start']) if getattr(db,'worklog_task_sync',False) else match_task(db,u,s['label'])
            linked=f'CV-{linked}' if isinstance(linked,int) else linked or 'unlinked'
            items.append(f"• {safe(s['label'])} | {linked} | {ts_label(s['start'])} → {ts_label(s['end']) if s['end'] is not None else 'no exit'} | {state}")
        for e in flags:items.append('⚠ '+ts_label(e['ts'])+' | '+event_summary(db,e))
    return chunks(f'*Work session {period} report — IST*\nBased on posted timestamps, not verified active editing or attendance.',items or ['No recorded sessions in this period.'])

def stale(db,ch,dt=None,hours=12):
    dt=dt or now();hi=us(dt);ss,_=sessions(db,ch)
    with db.tx() as c:
        for s in ss:
            if s['end'] is None and hi-s['start']>=hours*3600000000:
                key=f"worklog-stale:{ch}:{s['actor']}:{s['start']}:{s['key'][1]}:{s['key'][2]}"
                notice(c,key,f"*Missing exit / long open session* | {safe(s['actor'])} | {safe(s['label'])}\nEntered {ts_label(s['start'])}; elapsed {duration(hi-s['start'])}. Verify with editor; no exit inferred.")

def deliver(db,n,central,active_channel=None):
    if active_channel is not None and (active_channel=='-' or n['key'].split(':',2)[1]!=active_channel):return None
    with db.lock:r=db.db.execute('SELECT body FROM worklog_alerts WHERE key=?',(n['key'],)).fetchone()
    return (central,[r[0]]) if r else None

def import_history(db,ch,client,days=7,max_pages=10):
    """Manual bounded recovery. No historical per-message notifications; never overwrite a newer edit."""
    oldest=(now()-timedelta(days=days)).timestamp();cursor=None;events=[];complete=False
    for _ in range(max_pages):
        kwargs={'channel':ch,'oldest':str(oldest),'limit':100}
        if cursor:kwargs['cursor']=cursor
        res=client.conversations_history(**kwargs)
        events.extend(res.get('messages',[]));cursor=(res.get('response_metadata') or {}).get('next_cursor')
        if not cursor and not res.get('has_more'):complete=True;break
        if not cursor:break
    count=0
    for msg in sorted(events,key=lambda m:float(m.get('ts',0))):
        if receive(db,ch,{**msg,'channel':ch},quiet=True):count+=1
    return count,complete


def recover_recent(db,ch,client):
    """Bounded recent history recovery; send one management summary rather than replay pings."""
    count,complete=import_history(db,ch,client,days=1,max_pages=5)
    if count or not complete:
        with db.tx() as c:
            key=f"worklog-recovery:{ch}:{stamp()}"
            notice(c,key,f"*Status log recovery* | {count} recent message records added/updated. "
                   +("Requested range fetched." if complete else "Partial range — check history and run `/cv-task worklog import`. ")
                   +" Review `/cv-task worklog today` for recalculated sessions.")
    return count,complete
