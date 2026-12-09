"""Reminder formatting and schedules. Never mention anyone outside the allowlist."""
from tracker import IST, local, now, TERMINAL
from datetime import timedelta, datetime
import re, os

def safe(s):
    # Prevent user-entered Slack formatting, mention injection and special broadcasts.
    return str(s or '').replace('&','&amp;').replace('<','&lt;').replace('>','&gt;').replace('@','＠').replace('`','ˋ').replace('*','∗').replace('_','＿').replace('~','～').replace('\n',' ').replace('\r',' ')
# Plain display names, never Slack mentions. Override/add aliases through .env.
DEFAULT_NAMES={'U07N2P2D465':'Suraj','U0A1G7MQ8HG':'Rahul','U04D8VCLSM6':'Nikhil'}
def person(user):
    names=dict(DEFAULT_NAMES)
    for entry in os.getenv('SLACK_DISPLAY_NAMES','').split(','):
        key,sep,value=entry.partition(':')
        if sep and re.fullmatch(r'[UW][A-Z0-9]+',key.strip()) and value.strip():names[key.strip()]=value.strip()[:80]
    return safe(names.get(user,user or 'Unassigned'))

def short_title(t):
    # Display-only cleanup. Preserve original title and instructions in audit/database.
    raw=' '.join(str(t.get('title') or '').split())
    q=re.match(r'^(?:edit|finish|complete|work on|create)\s+[“"]([^”"]+)[”"](?:\s*[.!:]?\s*(?:top priority|highest priority|high priority|urgent|\(?P[0-3]\)?|complete this by|finish this by|due\b).*)?$',raw,re.I)
    if q and re.search(r'\b[A-Z]{2,}\d{3,}\b',q[1],re.I):raw=q[1]
    elif re.match(r'^(?:edit|finish|complete|work on|create)\s+[A-Z]{2,}\d{3,}\b',raw,re.I):
        raw=re.sub(r'^(?:edit|finish|complete|work on|create)\s+','',raw,flags=re.I)
    # Only strip clearly separated instruction suffixes on coded tasks.
    if re.match(r'^[A-Z]{2,}\d{3,}\b',raw,re.I):
        raw=re.split(r'[.;]\s+(?=(?:top priority|highest priority|high priority|low priority|urgent|\(?P[0-3]\)?|complete this by|finish this by|due\b))',raw,maxsplit=1,flags=re.I)[0]
    return safe(raw[:180]+('…' if len(raw)>180 else ''))

def short_due(t,dt=None):
    if not t.get('due'):return 'No deadline'
    due=datetime.fromisoformat(t['due']).astimezone(IST);today=(dt or now()).astimezone(IST).date()
    day='Today' if due.date()==today else 'Tomorrow' if due.date()==today+timedelta(days=1) else due.strftime('%d %b') if due.year==today.year else due.strftime('%d %b %Y')
    clock=due.strftime('%I:%M %p').lstrip('0').replace(':00 ',' ')
    return f'{day}, {clock} IST'

def progress_text(t):return safe(t.get('progress_text'))

def line(t,dt=None):
    text=f"• *{short_title(t)}* (CV-{t['id']}) — {t['priority']} · {t['status']}"
    if t.get('due'):text+=' · '+short_due(t,dt)
    if t.get('note') and t['status'] in ('Paused','Blocked','Revisions Required'):text+='\n  '+safe(t['note'])
    if t.get('render') and t['status']=='Ready for Review': text+=f" · v{t['version']} <{t['render'].replace('&','&amp;')}|render>"
    if t.get('shared_id'):text+=f' · SV-{t["shared_id"]} · '+safe(t.get('segment'))
    return text

def task_update(t,action,dt=None,owner=False,include_note=False):
    labels={'worklog_start':'In Progress','worklog_pause':'Paused · Session ended','assign':'Assigned','publish':'Assigned','start':'In Progress','pause':'Paused','block':'Blocked','submit':'Ready for Review','approve':'Approved','revise':'Revisions Required','cancel':'Cancelled','reopen':'Reopened','priority':'Priority updated','plan':'Priority / deadline updated','due':'Deadline updated','reassign':'Reassigned','reviewer':'Reviewer updated','progress':'Progress'}
    icons={'worklog_start':'▶️','worklog_pause':'⏸️','assign':'📋','publish':'📋','start':'▶️','pause':'⏸️','block':'⚠️','submit':'📤','approve':'✅','revise':'🔁','cancel':'❌','progress':'📊','priority':'⚡','plan':'⚡','due':'📅'}
    title=f"{icons.get(action,'•')} *{short_title(t)}* · CV-{t['id']}"
    who=person(t['owner'])+' · ' if owner else ''
    detail=labels.get(action,safe(action).replace('_',' ').capitalize())
    if not owner and action in ('assign','publish'):detail='New assignment'
    if action=='progress':detail='Progress: '+(progress_text(t) or 'Not specified')
    elif action in ('assign','publish','reopen','reassign','priority','plan','due'):
        detail+=' · '+t['priority']
        if t.get('due') or action in ('due','plan'):detail+=' · Due '+short_due(t,dt) if t.get('due') else ' · No deadline'
    elif action=='submit':
        detail+=f" · V{t['version']}"
        if owner and t.get('render'):detail+=f" · <{t['render'].replace('&','&amp;')}|Review>"
    elif include_note and action in ('pause','block','revise','cancel') and t.get('note'):detail+=' — '+safe(t['note'])
    elif action=='reviewer' and t.get('reviewer'):detail+=' · '+person(t['reviewer'])
    if t.get('shared_id'):detail+=f' · SV-{t["shared_id"]} · '+safe(t.get('segment'))
    return title+'\n'+who+detail

def schedule(db,dt=None):
    dt=(dt or now()).astimezone(IST)
    if dt.weekday()==6: return
    slots=[('morning',10,15),('overdue',12,0),('review',15,0),('evening',18,0),('daily',19,0)]
    if dt.weekday()==5: slots.append(('weekly',19,5))
    for kind,h,m in slots:
        start=dt.replace(hour=h,minute=m,second=0,microsecond=0)
        # A brief outage is caught up; don't flood the channel with old reminders on restart.
        if start<=dt<start+timedelta(minutes=60):
            for u in db.allowed(): db.enqueue(f'{dt.date()}:{kind}:{u}',kind,u)

def render(db,n,dt=None):
    u=n['user_id']; allowed=db.allowed()
    if not u or u not in allowed: return None
    dt=dt or now(); kind=n['kind']; mention=f'<@{u}>'
    if kind=='auto_review':
        with db.lock: count=db.db.execute("SELECT COUNT(*) FROM auto_inbox WHERE state='review'").fetchone()[0]
        return [f'{mention} — *{count} automatic task proposal(s) need review.* Open `/cv-task auto queue` privately.'] if count else None
    if n['task_id']:
        t=db.get(n['task_id'])
        if kind=='reviewer':
            if t['reviewer']!=u or t['status']!='Ready for Review': return None
            return [f'{mention} — *Render ready for your review*\n'+line(t)]
        if t['owner']!=u: return None
        if kind=='resume' and t['status']!='Paused': return None
        if kind=='assignment' and t['status'] in TERMINAL: return None
        prefix={'resume':'Paused work still pending — resume when available','assignment':'New assignment','change':'Task updated'}[kind]
        return [f'{mention} — *{prefix}*\n'+line(t)]
    rows=db.rows(u); allrows=db.rows(u,True)
    # Review reminders are also delivered to a manually allowlisted reviewer; never ping the original owner in these notices.
    reviews=[t for t in db.rows() if t['reviewer']==u and t['status']=='Ready for Review' and t['owner']!=u]
    past=lambda t: t['due'] and t['due']<=dt.isoformat(timespec='seconds')
    soon=lambda t: t['due'] and t['due']<=(dt+timedelta(hours=24)).isoformat(timespec='seconds')
    if kind=='overdue': rows=[t for t in rows if past(t) or t['status']=='Assigned']; reviews=[]
    elif kind=='review': rows=[t for t in rows if t['status']=='Ready for Review' or soon(t)]
    elif kind=='evening': reviews=[]
    elif kind in ('daily','weekly'):
        d=dt.astimezone(IST); start=d.replace(hour=0,minute=0,second=0,microsecond=0)
        if kind=='weekly': start-=timedelta(days=d.weekday())
        approved=[t for t in allrows if t['approved_at'] and t['status']=='Approved' and t['approved_at']>=start.astimezone(dt.tzinfo).isoformat(timespec='seconds')]
        header=f'{mention} — *{"Weekly" if kind=="weekly" else "Daily"} summary* | Approved: {len(approved)} | Open: {len(rows)} | Overdue: {sum(bool(past(t)) for t in rows)}'
        if not rows and not approved: return None
        return chunks(header,[line(t) for t in rows]+['Approved: '+line(t) for t in approved])
    if not rows and not reviews: return None
    titles={'morning':'Morning task queue','checkin':'Your pending tasks','overdue':'Overdue / unstarted tasks','review':'Reviews and upcoming deadlines','evening':'Unfinished tasks'}
    items=[('OVERDUE — ' if past(t) else '')+line(t) for t in rows]+['REVIEW NEEDED — '+line(t) for t in reviews]
    return chunks(f'{mention} — *{titles[kind]}*',items)

def chunks(header,items):
    # Keep each message within recommended Slack text size; mention only on first page.
    out=[]; current=header
    for item in items:
        if len(current)+len(item)+1>3500:
            out.append(current);current='Continued task queue'
        current+='\n'+item
    if current: out.append(current)
    return out
