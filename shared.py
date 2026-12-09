"""Shared video assignments and one combined review; no AI or external data processing."""
import re, logging
from urllib.parse import urlsplit
from datetime import datetime, timezone
from tracker import clean, uid, link, stamp, now, TERMINAL

log=logging.getLogger('cinevire.review')
CODE=re.compile(r'\b[A-Z]{2,}\d{3,}\b',re.I)

def identity(title):
    codes={x.upper() for x in CODE.findall(title)}
    if len(codes)==1:return ('code',next(iter(codes)))
    text=re.sub(r'\s*[-–—:]?\s*thread\s*(?::thread:|🧵)?\s*$','',title,flags=re.I)
    return ('title',' '.join(re.findall(r'\w+',text.casefold())))

def root_identity(text):
    text=re.sub(r'<https?://[^>|]+\|([^>]+)>',r'\1',text)
    text=re.sub(r'https?://[^\s<>|]+','',text).strip()
    return identity(text) if text else None

def create(db,c,key,actor,args,manager,admin,channel):
    if not manager:raise ValueError('Manager permission required.')
    if len(args)!=9:raise ValueError('Select two editors, their timeline parts, project, title, priority, deadline and submitter.')
    a,b,part1,part2,project,title,priority,due,submitter=args
    a,b=uid(a),uid(b);part1,part2=clean(part1,120),clean(part2,120);title=clean(title);project=clean(project,150)
    if a==b:raise ValueError('Select two different editors.')
    if part1.casefold()==part2.casefold():raise ValueError('Enter distinct timeline parts.')
    if submitter not in ('either','first','second'):raise ValueError('Choose the combined render submitter.')
    submitter={'either':None,'first':a,'second':b}[submitter]
    central=getattr(db,'central_channel',None);resolver=getattr(db,'central_assignment_route',None)
    if resolver and (channel!=central or any(not resolver(u) for u in (a,b))):raise ValueError('Create from App Home / manager channel after configuring both editor routes.')
    ident=identity(title)
    if any(identity(t['title'])==ident and (t['owner'] in (a,b) or t.get('shared_id')) for t in db.rows()):raise ValueError('Matching open assignment already exists. Resolve it before creating a shared video.')
    g=c.execute('INSERT INTO shared_videos(title,project,submitter,created_at) VALUES(?,?,?,?)',(title,project,submitter,stamp())).lastrowid
    ids=[]
    for i,(owner,part) in enumerate(((a,part1),(b,part2))):
        db._command(c,key+':part:'+str(i),actor,'assign',[owner,project,title,priority,due],manager,admin,shared=(g,part))
        ids.append(c.execute('SELECT id FROM tasks WHERE shared_id=? AND owner=?',(g,owner)).fetchone()[0])
    return f'SV-{g}: shared video assigned (CV-{ids[0]}, CV-{ids[1]}).'

def group(db,c,row):
    if not row['shared_id']:return None,[]
    g=c.execute('SELECT * FROM shared_videos WHERE id=?',(row['shared_id'],)).fetchone()
    members=c.execute('SELECT * FROM tasks WHERE shared_id=? ORDER BY id',(row['shared_id'],)).fetchall()
    if not g or len(members)!=2:raise ValueError('Shared assignment is incomplete; ask administrator.')
    return g,members

def mutate(db,c,key,actor,verb,args,manager,admin):
    row=db._get(c,args[0]);g,members=group(db,c,row)
    if not g:return db._command(c,key,actor,verb,args,manager,admin)
    if not manager and row['owner']!=actor:raise ValueError('Only the task owner or a manager can update this task.')
    if verb=='submit':
        if not manager and g['submitter'] and g['submitter']!=actor:raise ValueError('Only the designated combined-render submitter or manager can submit.')
        url=link(args[1]);
        if any(m['status'] in TERMINAL for m in members):raise ValueError('Shared video is closed; a manager must reopen it first.')
        if all(m['status']=='Ready for Review' and m['render']==url for m in members):return f'SV-{g["id"]}: combined render already registered.'
    elif not manager:raise ValueError('Manager permission required.')
    if verb in ('approve','revise') and any(m['status']!='Ready for Review' for m in members):raise ValueError('Both parts must be awaiting combined review.')
    if verb=='reopen' and any(m['status'] not in TERMINAL for m in members):raise ValueError('Both parts must be closed before reopening.')
    if verb=='cancel' and any(m['status'] in TERMINAL for m in members):raise ValueError('Shared video is already closed.')
    for m in members:db._command(c,key+':part:'+str(m['id']),actor,verb,[f'CV-{m["id"]}']+args[1:],True,admin)
    return f'SV-{g["id"]}: {db._get(c,row["id"])["status"]} — both parts.'

def info(db,t):
    if not t.get('shared_id'):return None
    with db.lock:
        g=db.db.execute('SELECT * FROM shared_videos WHERE id=?',(t['shared_id'],)).fetchone()
        members=[dict(r) for r in db.db.execute('SELECT * FROM tasks WHERE shared_id=? ORDER BY id',(t['shared_id'],))]
    return (dict(g),members) if g else None

def frame_urls(text):
    out=[]
    for v in re.findall(r'https?://[^\s<>|]+',text or '',re.I):
        v=v.rstrip('.,;)');p=urlsplit(v)
        if p.scheme=='https' and p.hostname and (p.hostname=='f.io' or p.hostname=='frame.io' or p.hostname.endswith('.frame.io')) and p.path.strip('/') and v not in out:out.append(v)
    return out

def notify(db,channel,ts,reason,prefix="Shared video review"):
    from delivery import safe
    key='shared-review-alert:'+channel+':'+ts
    body='⚠ '+prefix+' not applied — '+safe(reason)+f' · <https://slack.com/archives/{channel}/p{ts.replace(chr(46),"")}|Review message>'
    with db.tx() as c:
        c.execute('INSERT OR IGNORE INTO shared_review_alerts VALUES(?,?)',(key,body))
        db._notice(c,key,'shared_review_alert')

def receive(db,event,channel,managers,client=None):
    """Accept a fresh Frame.io link from an assigned editor for a single or shared video.
    Return True if this is a review candidate (including rejected candidates).
    Existing thread roots can be fetched by exact timestamp using channel history.
    """
    if event.get('channel')!=channel or event.get('subtype') or event.get('bot_id') or event.get('app_id'):return False
    ts=event.get('ts','');root=event.get('thread_ts');actor=event.get('user');text=event.get('text','')
    if not actor or not re.fullmatch(r'\d+\.\d+',ts):return False
    try:age=(now()-datetime.fromtimestamp(float(ts),timezone.utc)).total_seconds()
    except (ValueError,OverflowError,OSError):return False
    if not -60<=age<=900:return False
    if not root or root==ts:
        with db.tx() as c:c.execute('INSERT OR IGNORE INTO review_roots VALUES(?,?,?)',(channel,ts,text[:1000]))
        # A root can itself contain the render, but needs a video identity to match.
        if not frame_urls(text):return False
        root=ts
    if not re.fullmatch(r'\d+\.\d+',root):return False
    urls=frame_urls(text)
    if not urls:return False
    with db.lock:
        bound=db.db.execute('SELECT * FROM shared_videos WHERE review_channel=? AND review_thread=?',(channel,root)).fetchone()
        saved=db.db.execute('SELECT title FROM review_roots WHERE channel=? AND ts=?',(channel,root)).fetchone()
        single_bound=db.db.execute('SELECT * FROM single_review_threads WHERE channel=? AND thread=?',(channel,root)).fetchone()
        singles=[t for t in db.rows(actor) if not t.get('shared_id')]
        groups=[dict(x) for x in db.db.execute("SELECT g.* FROM shared_videos g WHERE EXISTS(SELECT 1 FROM tasks t WHERE t.shared_id=g.id AND t.status NOT IN ('Approved','Cancelled'))")]
    if not bound and not single_bound and not saved and client and (groups or singles):
        # conversations.history is available for bot-member channels; no public-channel replies scope needed.
        try:data=client.conversations_history(channel=channel,oldest=root,latest=root,inclusive=True,limit=1)
        except Exception:
            if singles:notify(db,channel,ts,'Could not read the review thread title. Use Submit render from App Home.',prefix='Video review')
            elif any(actor==t['owner'] and t.get('shared_id') for t in db.rows()):notify(db,channel,ts,'Could not read the review thread title. Use Submit combined from App Home.')
            return True
        matches=[m for m in data.get('messages',[]) if m.get('ts')==root and not m.get('bot_id') and not m.get('subtype')]
        if matches:
            with db.tx() as c:c.execute('INSERT OR IGNORE INTO review_roots VALUES(?,?,?)',(channel,root,matches[0].get('text','')[:1000]))
            saved=(matches[0].get('text',''),)
    hits=[dict(bound)] if bound else [g for g in groups if saved and identity(saved[0])==identity(g['title'])]
    # Single-editor assignments were not handled at all in V5.6.1.
    # Match the root (not arbitrary reply text) to the actual sender's open tasks.
    # Strip Slack's link markup for root messages containing a labeled review URL.
    ident=root_identity(saved[0]) if saved else None
    normal_hits=[t for t in singles if ident==identity(t['title'])] if ident else []
    if single_bound:
        try:t=db.get(single_bound['task_id'])
        except ValueError:return True
        if any(x['id']!=t['id'] for x in normal_hits):
            notify(db,channel,ts,f'Thread already belongs to CV-{t["id"]}. Use a new matching thread or Submit render from App Home.',prefix='Video review');return True
        normal_hits=[t] if t['owner']==actor and t['status'] not in TERMINAL else []
        if not normal_hits:return True # never bind a previously used thread to a new task
    if not bound and (normal_hits or single_bound):
        if len(normal_hits)!=1 or len(urls)!=1 or hits:
            notify(db,channel,ts,'Ambiguous video or multiple Frame.io links. Use Submit render from App Home.',prefix='Video review');return True
        t=normal_hits[0]
        try:
            result=db.command('review:'+channel+':'+ts,actor,'single_review',[f'CV-{t["id"]}',urls[0],channel,root,ts],False,False,channel)
            log.info('REVIEW single CV-%s: %s',t['id'],result)
        except ValueError as e:notify(db,channel,ts,str(e),prefix='Video review')
        return True
    if not hits and singles:
        notify(db,channel,ts,'No matching open assignment for the thread. Use Submit render from App Home.',prefix='Video review');return True
    if not hits:
        if not saved and any(actor==t['owner'] and t.get('shared_id') for t in db.rows()):
            notify(db,channel,ts,'Review thread title unavailable. Use Submit combined from App Home.');return True
        return False
    with db.lock:
        def alert(reason):notify(db,channel,ts,reason)
        if len(hits)!=1 or len(urls)!=1:alert('ambiguous video or multiple Frame.io links');return True
        g=hits[0];members=[dict(x) for x in db.db.execute('SELECT * FROM tasks WHERE shared_id=? ORDER BY id',(g['id'],))]
        if len(members)!=2:return True
        if actor not in {m['owner'] for m in members}:return True # managers' feedback links are not submissions
        if g['submitter'] and actor!=g['submitter']:alert('link posted by non-designated editor');return True
        if g['review_thread'] and (g['review_channel'],g['review_thread'])!=(channel,root):alert('video already linked to another review thread');return True
        if any(m['status'] in TERMINAL for m in members):return True
        if datetime.fromtimestamp(float(ts),timezone.utc)<datetime.fromisoformat(g['created_at']):return True
        if g['last_review_ts'] and float(ts)<=float(g['last_review_ts']):return True
        if all(m['render']==urls[0] for m in members):return True
        # Reject a late event from before the latest submission/revision decision.
        decision=db.db.execute("SELECT MAX(a.at) FROM audit a JOIN tasks t ON a.task_id=t.id WHERE t.shared_id=? AND a.action IN ('submit','approve','revise','reopen','cancel')",(g['id'],)).fetchone()[0]
        if decision and datetime.fromtimestamp(float(ts),timezone.utc)<datetime.fromisoformat(decision):return True
        mine=next(m for m in members if m['owner']==actor)
        # Bind and apply in the same DB transaction through Tracker.command; no duplicate version on Slack retries.
        try:db.command('review:'+channel+':'+ts,actor,'shared_review',[f'CV-{mine["id"]}',urls[0],channel,root,ts],False,False,channel)
        except ValueError as e:alert(str(e));return True
    return True
