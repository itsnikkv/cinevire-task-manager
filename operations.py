"""V4 notification routing and durable, task-specific follow-ups.
All employee pings require both explicit allowlist and an authorized home channel.
Management summaries never ping employees; all task details are sanitized.
"""
import re
from datetime import timedelta, datetime, timezone
from tracker import now, stamp, IST, uid, local, TERMINAL
from delivery import safe, chunks, render, schedule, short_title, short_due, person, task_update, progress_text
from worklog import task_time_line

ACTIVE_WORK={'Assigned','In Progress','Revisions Required'}
INTERVAL={'P0':30,'P1':60,'P2':180,'P3':0}

def init(db,central=None,managers=None):
    db.management_events=True
    if central is not None:
        db.central_channel=central
        db.central_assignment_route=lambda owner: None if owner in (managers or set()) else route(db,owner,central,managers or set())
    with db.tx() as c:
        c.execute('CREATE TABLE IF NOT EXISTS reminder_routes(user_id TEXT PRIMARY KEY, channel TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS followup_settings(task_id INTEGER PRIMARY KEY REFERENCES tasks(id), minutes INTEGER NOT NULL, changed_at TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS followup_meta(key TEXT PRIMARY KEY, revision INTEGER NOT NULL, minutes INTEGER NOT NULL)')

def routes(db):
    with db.lock: return dict(db.db.execute('SELECT user_id,channel FROM reminder_routes'))

def route(db,user,central,managers):
    if user in managers: return central
    with db.lock:
        explicit=routes(db).get(user)
        if explicit is not None: return explicit if explicit!=central and explicit in db.synced() else None
        # Unique mapped editor channel from existing V3 setup. No guess when shared or ambiguous.
        channels=[r[0] for r in db.db.execute('SELECT channel FROM auto_channels WHERE owner=?',(user,)) if r[0] in db.synced() and r[0]!=central]
        return channels[0] if len(channels)==1 else None

def set_route(db,user,channel,central,actor,admin):
    if actor!=admin: raise ValueError('Admin only.')
    user=uid(user)
    if channel!='-' and (channel==central or channel not in db.synced()): raise ValueError('Enable sync in the intended editor work channel first.')
    with db.tx() as c:
        c.execute('INSERT INTO reminder_routes VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET channel=excluded.channel',(user,channel))
        db._audit(c,None,actor,'reminder_route',None,{'user_id':user,'channel':channel})
    return 'Reminder route '+('disabled' if channel=='-' else 'saved')+'. Allowlist unchanged.'

def publish(db,task,central,managers,actor):
    """Manager-requested recovery of an existing open assignment, not a new task."""
    if actor not in managers:raise ValueError('Manager permission required.')
    with db.tx() as c:
        t=db._get(c,task);n=t['id'];owner=t['owner']
        if t['status'] in TERMINAL:raise ValueError('Task is already closed.')
        dest=route(db,owner,central,managers)
        if not dest or dest==central:raise ValueError('No authorized editor channel. Configure sync and route first.')
        current=c.execute('SELECT channel FROM task_channels WHERE task_id=?',(n,)).fetchone()
        if current and current[0]!=dest:raise ValueError('Task is linked to another channel; no automatic cross-channel move.')
        previous=c.execute("SELECT n.state FROM notices n JOIN sync_payload s ON s.key=n.key WHERE n.task_id=? AND s.channel=? AND s.action IN ('assign','publish') AND n.state IN ('pending','sending','sent','uncertain')",(n,dest)).fetchone()
        if previous:return f'CV-{n}: assignment already queued, delivered or uncertain ({previous[0]}). Check Slack before retrying.'
        old=c.execute("SELECT state FROM notices WHERE task_id=? AND kind='assignment' AND state IN ('sending','sent','uncertain')",(n,)).fetchone()
        if old:raise ValueError('An earlier assignment notification was sent or may have been sent. Check the destination before manually posting; no duplicate queued.')
        c.execute('INSERT OR IGNORE INTO task_channels VALUES(?,?)',(n,dest))
        c.execute("UPDATE notices SET state='skipped',error='Replaced by channel publication' WHERE task_id=? AND kind='assignment' AND state='pending'",(n,))
        db._audit(c,n,actor,'publish',t,t)
        aid=c.execute('SELECT last_insert_rowid()').fetchone()[0];key=f'publish:{n}:{aid}'
        import json
        c.execute('INSERT INTO sync_payload VALUES(?,?,?,?)',(key,dest,json.dumps(dict(t)),'publish'))
        db._notice(c,key,'channel_sync',n)
        return f'CV-{n} linked and queued for <#{dest}>. Existing task retained.'

def interval(db,t):
    row=db.db.execute('SELECT minutes,changed_at FROM followup_settings WHERE task_id=?',(t['id'],)).fetchone()
    return (row[0],row[1]) if row else (INTERVAL[t['priority']],t['updated_at'])

def configure(db,task,value,actor,managers,key=None):
    from uuid import uuid4
    return db.command(key or 'followup-config:'+uuid4().hex,actor,'followup',[task,value],actor in managers)

def compact(t,dt=None):
    return f"• *{short_title(t)}* (CV-{t['id']}) — {t['priority']} · {t['status']}"+(f" · {short_due(t,dt)}" if t.get("due") else "")+(f" · SV-{t['shared_id']} · {safe(t['segment'])}" if t.get('shared_id') else '')

def work_hours(dt):
    d=dt.astimezone(IST);return d.weekday()!=6 and (10,15)<=(d.hour,d.minute)<(19,0)

def tick(db,central,managers,dt=None):
    dt=(dt or now()).astimezone(timezone.utc);d=dt.astimezone(IST)
    schedule(db,dt)
    if d.weekday()==6:return
    # Separate non-pinging reports for managers. These are reports, not employee reminders.
    for kind,h,m in [('morning',10,15),('midday',12,0),('reviews',15,0),('evening',18,0),('daily',19,0)]+([('weekly',19,5)] if d.weekday()==5 else []):
        start=d.replace(hour=h,minute=m,second=0,microsecond=0)
        if start<=d<start+timedelta(minutes=60):db.enqueue(f'{d.date()}:management:{kind}','management_'+kind)
    if not work_hours(dt):return
    with db.tx() as c:
        for t in db.rows():
            if t['status'] not in ACTIVE_WORK or t['owner'] not in db.allowed() or not route(db,t['owner'],central,managers):continue
            minutes,changed=interval(db,t)
            if not minutes:continue
            rev=db.revision(t['id']);base=max(t['updated_at'],changed);base_dt=datetime.fromisoformat(base)
            # Reset at the start of each working day, avoiding immediate overnight escalation.
            daystart=d.replace(hour=10,minute=15,second=0,microsecond=0).astimezone(timezone.utc)
            base_dt=max(base_dt,daystart)
            past=c.execute("SELECT n.created_at,n.state FROM notices n JOIN followup_meta m ON n.key=m.key WHERE n.task_id=? AND n.kind='followup' AND m.revision=? AND m.minutes=? AND n.created_at>=? AND n.state IN ('pending','sending','sent','uncertain','failed') ORDER BY n.created_at DESC",(t['id'],rev,minutes,stamp(base_dt))).fetchall()
            if any(x['state'] in ('pending','sending') for x in past):continue
            # Uncertain/failed deliveries are surfaced to managers, never blindly reissued.
            if any(x['state'] in ('uncertain','failed') for x in past):continue
            last=datetime.fromisoformat(past[0]['created_at']) if past else base_dt
            if dt<last+timedelta(minutes=minutes):continue
            if len(past)>=2:
                key=f"followup-escalate:{t['id']}:{rev}:{d.date()}"
                cur=c.execute('INSERT OR IGNORE INTO notices(key,kind,task_id,user_id,created_at) VALUES(?,?,?,?,?)',(key,'escalation',t['id'],t['owner'],stamp(dt)))
            else:
                key=f"followup:{t['id']}:{rev}:{d.date()}:{len(past)+1}"
                cur=c.execute('INSERT OR IGNORE INTO notices(key,kind,task_id,user_id,created_at) VALUES(?,?,?,?,?)',(key,'followup',t['id'],t['owner'],stamp(dt)))
            if cur.rowcount:c.execute('INSERT INTO followup_meta VALUES(?,?,?)',(key,rev,minutes))

def fresh_followup(db,n,t,dt):
    if t['status'] not in ACTIVE_WORK or t['owner']!=n['user_id'] or t['owner'] not in db.allowed() or not work_hours(dt):return False
    meta=db.db.execute('SELECT revision,minutes FROM followup_meta WHERE key=?',(n['key'],)).fetchone()
    return bool(meta and meta[0]==db.revision(t['id']) and meta[1]==interval(db,t)[0] and meta[1]>0 and datetime.fromisoformat(n['created_at']).astimezone(IST).date()==dt.astimezone(IST).date())

def report(db,kind,dt):
    rows=db.rows(); allrows=db.rows(include_closed=True);d=dt.astimezone(IST)
    start=d.replace(hour=0,minute=0,second=0,microsecond=0)
    if kind=='weekly':start-=timedelta(days=d.weekday())
    approved=[t for t in allrows if t['status']=='Approved' and t['approved_at'] and datetime.fromisoformat(t['approved_at'])>=start]
    overdue=[t for t in rows if t['due'] and datetime.fromisoformat(t['due'])<=dt]
    urgent=[t for t in rows if t['priority']=='P0']; reviews=[t for t in rows if t['status']=='Ready for Review'];blocked=[t for t in rows if t['status'] in ('Paused','Blocked')]
    problems=len(db.failures())
    with db.lock: proposals=db.db.execute("SELECT COUNT(*) FROM auto_inbox WHERE state IN ('review','error')").fetchone()[0]
    header=f'*Management {kind} report* | Open {len(rows)} · Urgent {len(urgent)} · Overdue {len(overdue)} · Review {len(reviews)}\nPaused/blocked {len(blocked)} · Approved {len(approved)} · Intake issues {proposals} · Delivery failures {problems}'
    selected=reviews if kind=='reviews' else overdue+ [t for t in urgent if t not in overdue] if kind=='midday' else rows
    return chunks(header,[compact(t,dt)+f" · {person(t['owner'])}"+(f" · {progress_text(t)}" if t.get('progress_text') else '')+(f'\n  {time_info}' if (time_info:=task_time_line(db,t,dt)) else '') for t in selected] or ['No matching open tasks.'])

def delivery(db,n,central,managers,dt=None):
    """Return destination/messages, or None. Revalidate all routing at send time."""
    dt=dt or now();k=n['kind'];u=n['user_id']
    if k=='shared_review_alert':
        r=db.db.execute('SELECT body FROM shared_review_alerts WHERE key=?',(n['key'],)).fetchone()
        return (central,[r[0]]) if r else None
    if k=='management_error':
        # Do not include source messages, credentials, or raw exception details.
        return central,['*Bot delivery issue — check `/cv-task failures` privately.* A notification failed or its outcome is uncertain. Do not blindly resend it.']
    if k.startswith('management_'):return central,report(db,k.removeprefix('management_'),dt)
    if k=='manager_event':
        # Use the audited snapshot, not whichever status happens to be current.
        import json
        aid=n['key'].rsplit(':',1)[-1]
        a=db.db.execute('SELECT action,after_json FROM audit WHERE id=? AND task_id=?',(aid,n['task_id'])).fetchone()
        if not a or not a['after_json']:return None
        t=json.loads(a['after_json'])
        if t.get('shared_id') and a['action'] in ('submit','approve','revise','cancel','reopen'):
            names=' / '.join(person(x[0]) for x in db.db.execute('SELECT owner FROM tasks WHERE shared_id=? ORDER BY id',(t['shared_id'],)))
            status={'submit':'Combined render ready · V'+str(t['version']),'approve':'Both parts approved','revise':'Revisions for both parts','cancel':'Both parts cancelled','reopen':'Both parts reopened'}[a['action']]
            msg=f"*{short_title(t)}* · SV-{t['shared_id']}\n{names} · {status}"
            if a['action']=='submit' and t.get('render'):msg+=f" · <{t['render'].replace('&','&amp;')}|Review>"
            return central,[msg]
        return central,[task_update(t,a['action'],dt,owner=True,include_note=True)]
    if k=='channel_sync':
        s=db.sync_message(n)
        if not s:return None
        ch,t,action=s
        # Historical snapshots must not replay stale details or ping old assignees.
        current=db.get(t['id'])
        if current['owner']!=t['owner']:return None
        if action in ('worklog_start','worklog_pause') and (route(db,t['owner'],central,managers)!=ch or current['status']!=t['status']):return None
        ping=f"<@{t['owner']}> — " if action in ('assign','publish') and t['owner'] in db.allowed() and route(db,t['owner'],central,managers)==ch else ''
        if action in ('assign','publish') and current['status'] in TERMINAL:return None
        return ch,[ping+task_update(current if action=='publish' else t,action,dt)]
    if not u or u not in db.allowed():return None
    dest=route(db,u,central,managers)
    if not dest:return None
    if k in ('followup','escalation'):
        t=db.get(n['task_id'])
        if not fresh_followup(db,n,t,dt):return None
        if k=='escalation':return central,['*Unanswered progress requests — manager action needed*\n'+compact(t,dt)+f" · {person(u)} — 2 unanswered requests."]
        return dest,[f"<@{u}> — *Progress update requested*\n"+compact(t,dt)+f"\nReply: `CV-{t['id']} progress 50% — ETA 5 PM` (example)."]
    if k in ('assignment','change') and n['task_id']:
        with db.lock:r=db.db.execute('SELECT channel FROM task_channels WHERE task_id=?',(n['task_id'],)).fetchone()
        if r and r[0]==dest and r[0] in db.synced():return None # origin channel sync covers it
    if k in ('daily','weekly'):return None # management digest replaces per-person reports
    if dest==central:
        msgs=render(db,n,dt);return (dest,msgs) if msgs else None
    # Work-channel reminders are metadata only, never expose reviewer queues, notes or render links.
    if k in ('reviewer','auto_review'):return None
    if n['task_id']:
        t=db.get(n['task_id'])
        if t['owner']!=u or (k=='resume' and t['status']!='Paused') or (k=='assignment' and t['status'] in TERMINAL):return None
        return dest,[f'<@{u}> — *'+{'resume':'Paused work remains pending','assignment':'New assignment','change':'Task updated'}.get(k,'Task update')+'*\n'+compact(t)]
    rows=db.rows(u)
    if k=='overdue':rows=[t for t in rows if t['status']=='Assigned' or (t['due'] and datetime.fromisoformat(t['due'])<=dt)]
    elif k=='review':rows=[t for t in rows if t['status']=='Ready for Review' or (t['due'] and datetime.fromisoformat(t['due'])<=dt+timedelta(hours=24))]
    if not rows:return None
    title={'morning':'Morning task queue','checkin':'Your pending tasks','overdue':'Overdue / unstarted tasks','review':'Reviews and upcoming deadlines','evening':'Unfinished tasks'}.get(k,'Task queue')
    return dest,chunks(f'<@{u}> — *{title}*',[compact(t,dt) for t in rows])
