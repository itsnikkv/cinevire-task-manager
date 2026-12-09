import os, re, time, logging, threading
from pathlib import Path
from datetime import datetime
from dotenv import load_dotenv
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_sdk.errors import SlackApiError
from tracker import Tracker, uid, IST, now, local
from delivery import render, schedule, line, safe, chunks, person
import checkin as ci
import panels
import home
import shared as sh
import operations as ops
import worklog as wl
from auto_tasks import Intake
from ai_parser import AIParser
load_dotenv()
logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
log=logging.getLogger('cinevire')
def required(k):
    v=os.environ.get(k,'').strip()
    if not v: raise SystemExit(f'Set {k} in .env before running.')
    return v
ADMIN=uid(required('SLACK_ADMIN_ID'))
MANAGERS={ADMIN}|{uid(x) for x in os.getenv('SLACK_MANAGER_IDS','').split(',') if x.strip()}
CHANNEL=required('REMINDER_CHANNEL_ID')
if not re.fullmatch(r'[CG][A-Z0-9]+',CHANNEL): raise SystemExit('REMINDER_CHANNEL_ID must be a Slack channel ID.')
WATCH={x.strip() for x in os.getenv('WATCH_CHANNEL_IDS','').split(',') if x.strip()}
DB=Path(os.getenv('DB_PATH','data/tasks.sqlite3')); DB.parent.mkdir(parents=True,exist_ok=True)
db=Tracker(DB); db.recover()
app=App(token=required('SLACK_BOT_TOKEN'))
panels.install(app,db,ADMIN,MANAGERS,log)
ai = AIParser() if os.getenv("AUTO_AI_ENABLED", "0") == "1" else None
intake = Intake(db,ADMIN,MANAGERS,CHANNEL,ai)
ops.init(db,CHANNEL,MANAGERS)
wl.init(db,task_sync=os.getenv("WORKLOG_TASK_SYNC","1")=="1")
REVIEW_CHANNEL=os.getenv("REVIEW_CHANNEL_ID","C0BC312T3RD").strip()
STATUS_CHANNEL=os.getenv("STATUS_CHANNEL_ID","C0AESKAP4Q0").strip()
def status_channel():return wl.get_channel(db,STATUS_CHANNEL)
db.worklog_active_channel=status_channel
home.install(app,db,ADMIN,MANAGERS,CHANNEL,intake,status_channel,log)
HELP='''*CineVire Task Manager — commands*
`/cv-task shared` — manager: assign a shared video to two editors.
`/cv-task` — open your private task dashboard. `/cv-task new` — assign via a form. `/cv-task bulk` — assign up to 20 tasks to one editor.
`/cv-task sync on` / `sync off` — admin only, enable/disable non-pinging updates in this channel.
`/cv-task publish CV-1` — manager: link and post an existing undelivered task to its authorized editor channel.
`/cv-task sync list` — list enabled channels. `/cv-task link CV-1` — admin, link an old task here.
`/cv-task auto on @member | Project | review` — admin: monitor this work channel. Use `-` instead of member for shared channels; use `live` after testing.
`/cv-task auto off` — admin: stop interpreting this channel. `/cv-task auto list` — view channel settings.
`/cv-task auto queue` — manager: inspect proposed actions privately. `/cv-task auto accept KEY` / `auto reject KEY` — resolve proposal.
Separate fields using ` | ` (spaces around the pipe).
`/cv-task add @member` / `remove @member` — admin only; reminders only, not task access.
`/cv-task members` — admin only; show reminder allowlist.
`/cv-task assign @member | Project | Task title | P1 | 2026-12-10 18:00 | - | -` — manager only. Deadline IST or `none`. Optional sixth field: source URL or `-`; seventh: CV-ID of current task to pause or `-`.
`/cv-task mine` — your open tasks. `/cv-task all` — manager's open tasks.
`/cv-task start CV-1`
`/cv-task pause CV-1 | reason` / `block CV-1 | reason`
`/cv-task submit CV-1 | https://example.com/render`
`/cv-task approve CV-1` / `revise CV-1 | feedback` — manager.
`/cv-task priority CV-1 | P0 | reason` / `due CV-1 | 2026-12-11 17:00` — manager.
`/cv-task reassign CV-1 | @member | reason` / `reviewer CV-1 | @member` — manager.
`/cv-task cancel CV-1 | reason` / `reopen CV-1 | reason` — manager.
`/cv-task history CV-1` — owner or manager.
`/cv-task failures` — admin only; delivery issues requiring review.
`/cv-task remind` — request your own queue in your authorized channel, only if allowlisted.
`/cv-task route @member` — admin: set this synced work channel as that editor's reminder destination.
`/cv-task route off @member` — disable that editor's route. `route list` — list explicit routes and V3 mapped channels.
`/cv-task progress CV-1 | 50% — ETA 5 PM` — owner or manager; records progress and resets follow-up timer.
`/cv-task followup CV-1 | 30` — manager: every 30 minutes (15–480); use `off` or `default`.
`/cv-task worklog today` / `week` — manager-only work session reports. `/cv-task worklog task CV-1` — task session time.
`/cv-task worklog on` — admin: designate this channel as the status log. `worklog off` disables tracking.
`/cv-task worklog import` — admin: recover up to 7 days of recent top-level entries, without per-entry alerts.
`/cv-task report` — private manager snapshot. `health` — private admin delivery/routing diagnostics.
`/cv-task checkin-status` — inspect your own morning check-in status.
`/cv-task checkin-reset` — admin only; reset your own daily check-in for testing.
No DM, @channel, @here or @everyone reminders are sent.'''
COUNTS={'add':(1,1),'remove':(1,1),'assign':(5,7),'start':(1,1),'pause':(2,2),'block':(2,2),'submit':(2,2),'approve':(1,1),'revise':(2,2),'priority':(3,3),'due':(2,2),'reassign':(3,3),'reviewer':(2,2),'cancel':(2,2),'reopen':(2,2),'history':(1,1),'progress':(2,2),'followup':(2,2)}
@app.command('/cv-task')
def handle(ack,command,respond,client):
    ack()
    actor=command['user_id']; raw=command.get('text','').strip(); verb,_,rest=raw.partition(' ');verb=verb.lower() or 'panel';a=re.split(r'\s+\|\s+',rest.strip()) if rest.strip() else []
    manager=actor in MANAGERS; admin=actor==ADMIN
    key='cmd:'+command.get('trigger_id','')
    def say(text): respond(text=text,response_type='ephemeral',unfurl_links=False,unfurl_media=False)
    try:
        channel=command.get('channel_id','')
        if verb=='panel':
            respond(text='Task dashboard',blocks=panels.dashboard(db,actor,manager,admin,channel),response_type='ephemeral');return
        if verb=='shared':
            if not manager:raise ValueError('Manager permission required.')
            client.views_open(trigger_id=command['trigger_id'],view=home.form_view('shared',CHANNEL,None,None,'all',0));return
        if verb in ('new','bulk'):
            if not manager:raise ValueError('Manager permission required.')
            client.views_open(trigger_id=command['trigger_id'],view=panels.modal(verb,channel));return
        if verb=='worklog':
            if not manager:raise ValueError('Manager permission required.')
            sub=rest.strip().lower() or 'today'
            if sub in ('on','off','import') and not admin:raise ValueError('Admin permission required.')
            if sub=='on':
                if channel==CHANNEL or channel in db.synced() or intake.config(channel):raise ValueError('Use the dedicated status channel, not a work or reminder channel.')
                wl.set_channel(db,channel);say('Status tracking enabled in this channel. Invite the bot here.');return
            if sub=='off':
                wl.set_channel(db,'-');say('Status tracking disabled. Stored logs retained.');return
            if sub=='import':
                ch=status_channel()
                if ch=='-':raise ValueError('Status tracking disabled.')
                say('Reading recent status messages. A private result will follow.')
                def recover_worklog():
                    try:
                        count,complete=wl.import_history(db,ch,client)
                        say(f'Work log import: {count} message records added/updated. '+('Requested range fetched.' if complete else 'Partial range: page limit or Slack pagination reached.')+' Use /cv-task worklog today or week.')
                    except Exception:
                        log.exception('Work log import failed');say('Work log import failed. Check bot membership, history scopes and Slack rate limits; existing logs retained.')
                threading.Thread(target=recover_worklog,daemon=True).start();return
            if sub.startswith('task '):
                t=db.get(sub.split(' ',1)[1]);say(line(t)+'\n'+(wl.task_time_line(db,t) or 'No linked sessions recorded.'));return
            if sub not in ('today','week'):raise ValueError('Use /cv-task worklog today, week, task CV-1, on, off or import.')
            if status_channel()=='-':raise ValueError('Status tracking disabled. Re-enable the original channel to view its records.')
            for msg in wl.report(db,status_channel(),sub):say(msg)
            return
        if verb=='route':
            if not admin:raise ValueError('Admin permission required.')
            if rest=='list':
                say('Explicit routes:\n'+('\n'.join(f'{u} → {c}' for u,c in ops.routes(db).items()) or 'None')+'\nV3 mapped channels:\n'+('\n'.join(f"{x['owner']} → {x['channel']}" for x in intake.configs() if x['owner']) or 'None'));return
            disable=rest.startswith('off '); target=rest[4:] if disable else rest
            say(ops.set_route(db,target,'-' if disable else channel,CHANNEL,actor,ADMIN));return
        if verb=='report':
            if not manager:raise ValueError('Manager permission required.')
            for msg in ops.report(db,'current',now()):say(msg)
            return
        if verb=='health':
            if not admin:raise ValueError('Admin permission required.')
            missing=[u for u in sorted(db.allowed()) if not ops.route(db,u,CHANNEL,MANAGERS)]
            say('Open tasks: '+str(len(db.rows()))+' | Queued notices: '+str(len(db.pending()))+' | Recent failures: '+str(len(db.failures()))+'\nAllowlisted users without a valid route: '+(', '.join(missing) or 'None')+'\nSynced channels: '+str(len(db.synced()))+' | Automatic intake channels: '+str(len(intake.configs())));return
        if verb=='sync':
            if not admin:raise ValueError('Admin permission required.')
            if rest=='list':say('Synced work channels: '+(', '.join(sorted(db.synced())) or 'None'));return
            if rest not in ('on','off'):raise ValueError('Use /cv-task sync on, off or list.')
            if channel==CHANNEL:raise ValueError('The reminder channel is reserved for allowlisted reminders.')
            db.sync_toggle(channel,rest=='on',actor,admin);say('Channel sync '+rest+'. New assignments here will be linked to this channel.' if rest=='on' else 'Channel sync disabled.');return
        if verb=='auto':
            sub,_,value=rest.partition(' ')
            if not manager:raise ValueError('Manager permission required.')
            if sub=='on':
                if not admin:raise ValueError('Admin permission required.')
                parts=re.split(r'\s+\|\s+',value.strip())
                if len(parts)!=3:raise ValueError('Use /cv-task auto on @member | Project | review (or - for a shared channel).')
                intake.enable(channel,*parts,actor);say('Automatic intake enabled in this channel: '+parts[2]+'. Only future messages are eligible.');return
            if sub=='off':intake.disable(channel,actor);say('Automatic intake disabled in this channel. Existing task sync is unchanged.');return
            if sub=='list':
                say('Automatic intake channels:\n'+'\n'.join(f"{x['channel']} | {x['owner'] or 'explicit mention'} | {safe(x['project'])} | {x['mode']}" for x in intake.configs()) if intake.configs() else 'No automatic intake channels.');return
            if sub=='queue':
                respond(text='Private task review queue',blocks=auto_queue(),response_type='ephemeral');return
            if sub in ('accept','reject'):say(intake.decide(value.strip(),sub=='accept',actor));return
            raise ValueError('Use /cv-task help for automatic intake commands.')
        if verb=='publish':
            say(ops.publish(db,rest,CHANNEL,MANAGERS,actor));return
        if verb=='link':
            db.bind(rest,channel,actor,admin);say('Task linked to this channel for future updates.');return
        if verb=='help': say(HELP);return
        if verb=='followup':
            if len(a)!=2:raise ValueError('Use /cv-task followup CV-1 | 30 (minutes), off, or default.')
            say(ops.configure(db,a[0],a[1],actor,MANAGERS,key));return
        if verb in COUNTS:
            lo,hi=COUNTS[verb]
            if not lo<=len(a)<=hi: raise ValueError('Incorrect number of fields. Use /cv-task help; separate fields with ` | `.')
        if verb=='members':
            if not admin: raise ValueError('Admin permission required.')
            say('Reminder allowlist: '+(', '.join(sorted(db.allowed())) or 'Empty — no one receives reminders.'));return
        if verb=='failures':
            if not admin: raise ValueError('Admin permission required.')
            say('\n'.join(safe(f"{x['key']}: {x['state']} — {x['error']}") for x in db.failures()) or 'No recorded delivery failures.');return
        if verb in ('mine','all'):
            if verb=='all' and not manager: raise ValueError('Manager permission required.')
            rows=db.rows(actor if verb=='mine' else None)
            for page in chunks('Open tasks:',[line(t)+(f" · {person(t['owner'])}" if manager else '')+("\n  "+time_info if (time_info:=wl.task_time_line(db,t)) else "") for t in rows] or ['No open tasks.']): say(page)
            return
        if verb=='history':
            rows=db.history(a[0],actor,manager)
            import json
            items=[]
            for r in rows:
                before=json.loads(r['before_json'] or '{}');after=json.loads(r['after_json'] or '{}');diff=[f'{k}: {safe(before.get(k))} → {safe(v)}' for k,v in after.items() if before.get(k)!=v and k not in ('id','updated_at')]
                items.append(f"{local(r['at'])} | {r['actor']} | {r['action']} | "+'; '.join(diff))
            for p in chunks('Task history (IST):',items): say(p)
            return
        if verb=='checkin-status':
            n=ci.status(db,actor); state=(n['state']+(' — '+str(n['error']) if n['error'] else '')) if n else 'not recorded'
            say(f"Your allowlist status: {'enabled' if actor in db.allowed() else 'disabled'}\nOpen tasks: {len(db.rows(actor))}\nToday’s check-in: {safe(state)}\nWatched channels: {', '.join(sorted(WATCH|db.synced())) or 'NONE'}");return
        if verb=='checkin-reset':
            if not admin: raise ValueError('Admin permission required.')
            say(ci.reset(db,actor));return
        if verb=='remind':
            if actor not in db.allowed(): raise ValueError('You are not on the reminder allowlist.')
            if key=='cmd:': raise ValueError('Missing command identifier.')
            if not ops.route(db,actor,CHANNEL,MANAGERS):raise ValueError('No authorized reminder route. Ask your admin.')
            db.enqueue(key,'checkin',actor);say('Queue requested.');return
        if verb not in COUNTS: raise ValueError('Unknown action. Use /cv-task help.')
        if key=='cmd:': raise ValueError('Missing command identifier; no change made.')
        say(db.command(key,actor,verb,a,manager,admin,channel))
    except (ValueError,IndexError) as e: say('Not changed: '+safe(str(e)))
    except Exception: log.exception('Command failed');say('Unexpected error. Check /cv-task mine or all before retrying; contact administrator.')

def auto_queue():
    import json
    entries=intake.pending(); blocks=[panels.section('*Automatic task review* — private to managers')]
    if not entries:return blocks+[panels.section('No pending proposals.')]
    for x in entries[:10]:
        q=json.loads(x['proposal']) if x['proposal'] else {}
        info=f"{x['key']} | {x['state']} | {safe(x['result'])}\n{safe(q.get('action',''))} {safe(' | '.join(q.get('args',[])))}"
        blocks.append(panels.section(info[:2500]))
        buttons=[]
        for verb in (['accept','reject'] if x['state']=='review' else ['reject']):
            buttons.append({'type':'button','text':panels.plain(verb.capitalize()),'action_id':'cv3_'+verb+'_'+x['key'],'value':x['key']})
        blocks.append(panels.actions(*buttons))
    if len(entries)>10:blocks.append(panels.section('Showing first 10. Resolve these and reopen the queue for more.'))
    return blocks

@app.action(re.compile(r'^cv3_(?:accept|reject)_'))
def decide_auto(ack,body,respond):
    ack()
    actor=body['user']['id']; a=body['actions'][0]
    try:
        result=intake.decide(a['value'],a['action_id'].startswith('cv3_accept_'),actor)
        respond(text=safe(result),blocks=[panels.section(safe(result))]+auto_queue(),replace_original=True,response_type='ephemeral')
    except Exception as e:
        log.warning('Proposal decision rejected: %s',type(e).__name__)
        respond(text='Proposal not applied; task may have changed. Use the private queue or manual command.',replace_original=False,response_type='ephemeral')

@app.event('message')
def checkin(event,body):
    if event.get('channel')==status_channel():
        try:
            if wl.receive(db,status_channel(),event):log.info('WORKLOG recorded channel=%s',event.get('channel'))
        except Exception:log.exception('Work log event failed')
        return # status messages are never interpreted as new tasks or greetings
    if event.get('channel')==REVIEW_CHANNEL:
        try:
            handled=sh.receive(db,event,REVIEW_CHANNEL,MANAGERS,app.client)
            if not event.get('subtype') and not event.get('bot_id'):
                log.info('REVIEW event channel=%s thread=%s handled=%s',REVIEW_CHANNEL,bool(event.get('thread_ts')),handled)
        except Exception:
            log.exception('Review intake failed; verify #review_links history access')
        return # review channel is not a task assignment / check-in source
    result=ci.process(db,event,WATCH|db.synced()) if ops.route(db,event.get('user'),CHANNEL,MANAGERS) else 'No authorized reminder route' if event.get('user') else 'Non-human event'
    try: intake.receive(event)
    except Exception: log.exception("Failed to persist task intake event")
    # Diagnostic metadata only: never print the message body, credentials or render links.
    if os.getenv('CHECKIN_DEBUG','1') == '1' and not event.get('bot_id') and not event.get('subtype'):
        log.info('CHECKIN channel=%s user=%s result=%s',event.get('channel'),event.get('user'),result)
    elif result == 'check-in queued':
        log.info('CHECKIN queued for %s',event.get('user'))

def auto_worker():
    last=0; worklog_last=time.monotonic()
    while True:
        try:
            intake.process()
            if os.getenv('AUTO_CATCHUP','1')=='1' and time.monotonic()-last>=300:
                intake.catchup(app.client);last=time.monotonic()
            if os.getenv('WORKLOG_CATCHUP','1')=='1' and status_channel()!='-' and time.monotonic()-worklog_last>=900:
                worklog_last=time.monotonic()
                try:wl.recover_recent(db,status_channel(),app.client)
                except Exception as e:
                    log.warning('WORKLOG recovery failed: %s',type(e).__name__)
                    with db.tx() as c:wl.notice(c,f'worklog-recovery-error:{status_channel()}:{now().astimezone(IST).date()}', '*Status history recovery failed* — verify bot membership and history scopes. Live events may still work. Check logs; run `/cv-task worklog import` after resolving.')
        except Exception: log.exception('Automatic intake worker failed')
        time.sleep(5)

def worker():
    while True:
        try:
            ops.tick(db,CHANNEL,MANAGERS)
            if status_channel()!='-':wl.stale(db,status_channel())
            for n in db.pending():
                # One process; lock covers allowlist lookup and send, so removal cannot race a queued send.
                with db.lock:
                    destination=None
                    try:
                        result=wl.deliver(db,n,CHANNEL,status_channel()) if n['kind']=='worklog_event' else ops.delivery(db,n,CHANNEL,MANAGERS)
                        if result and n['kind'] in ('management_daily','management_weekly') and status_channel()!='-':
                            result[1].extend(wl.report(db,status_channel(),'week' if n['kind']=='management_weekly' else 'today'))
                        destination,messages=result if result else (None,None)
                        if not messages:
                            db.state(n['key'],'skipped')
                            if n['kind']=='checkin': log.info('CHECKIN delivery skipped: no eligible tasks or recipient')
                            continue
                        db.state(n['key'],'sending')
                        for msg in messages:
                            app.client.chat_postMessage(channel=destination,text=msg,unfurl_links=False,unfurl_media=False,link_names=False)
                        db.state(n['key'],'sent')
                        if n['kind']=='checkin': log.info('CHECKIN delivery sent to authorized channel')
                    except SlackApiError as e:
                        # A partial multi-page send or unknown result must be reviewed before manual retry.
                        db.state(n['key'],'failed',str(e.response.get('error','slack_error')));log.warning('Slack delivery rejected: %s',e.response.get('error'))
                        if destination!=CHANNEL and n['kind']!='management_error':db.enqueue(now().astimezone(IST).strftime('%Y-%m-%d-%H')+':management_error','management_error')
                    except Exception as e:
                        db.state(n['key'],'uncertain',type(e).__name__);log.exception('Delivery outcome uncertain')
                        if n['kind']!='management_error' and destination!=CHANNEL:db.enqueue(now().astimezone(IST).strftime('%Y-%m-%d-%H')+':management_error','management_error')
        except Exception: log.exception('Reminder worker failed')
        time.sleep(20)

if __name__=='__main__':
    from instance_lock import acquire
    instance_guard=acquire(DB)
    auth=app.client.auth_test();log.info('Connected to Slack workspace %s; reminder channel %s',auth.get('team_id'),CHANNEL)
    log.info('WORKLOG status channel: %s',status_channel())
    log.info('CHECKIN watched channels: %s', ', '.join(sorted(WATCH|db.synced())) or 'NONE (set WATCH_CHANNEL_IDS in .env)')
    # A fresh DB starts with no recipients. No auto-enrollment based on channel membership.
    threading.Thread(target=worker,daemon=True).start()
    threading.Thread(target=auto_worker,daemon=True).start()
    SocketModeHandler(app,required('SLACK_APP_TOKEN')).start()
