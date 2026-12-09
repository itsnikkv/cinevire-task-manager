"""Private Slack App Home. Uses existing transactional task engine, not a second tracker."""
import json, re
from datetime import datetime
from uuid import uuid4
from tracker import now, IST, TERMINAL
from delivery import safe, person, short_title, short_due
from worklog import task_time_line
import panels as p
import operations as ops
import worklog as wl
import shared as sh

FILTERS={'all':'All open tasks','progress':'In progress','review':'Awaiting review','overdue':'Overdue','paused':'Paused / blocked','closed':'Closed tasks','mine':'My tasks'}
REPORTS={'reports','today','week','activity','proposals','settings'}
TASK_FORMS={'pause','block','submit','revise','priority','progress','followup','due','reassign','reviewer','cancel','reopen'}
MANAGER_TASK={'approve','revise','priority','followup','due','reassign','reviewer','cancel','reopen','publish'}
ADMIN={'settings','add','remove','route','unroute','sync_on','sync_off'}
MANAGER={'new','bulk','shared','reports','today','week','activity','proposals','accept','reject'}|MANAGER_TASK
PAGE=6

def b(label,verb,task=None,rev=None,mode='all',page=0,style=None):
    # Unique identifiers within a view even when actions repeat in cards.
    elem={'type':'button','text':p.plain(label),'action_id':'cvhome_'+uuid4().hex,'value':json.dumps([verb,task,rev,mode,page])}
    if style:elem['style']=style
    if verb=='approve':elem['confirm']={'title':p.plain('Approve render?'),'text':p.plain('This completes the task (both parts for a shared video).'),'confirm':p.plain('Approve'),'deny':p.plain('Cancel')};
    return elem

def header(text):return {'type':'header','text':p.plain(text)}
def ctx(text):return {'type':'context','elements':[{'type':'mrkdwn','text':text[:2900]}]}
def split_sections(text):
    # Slack section text limit is 3000; preserve all report content over blocks.
    return [p.section(text[i:i+2700]) for i in range(0,len(text),2700)]
def allowed(verb,actor,managers,admin):
    if verb in ADMIN and actor!=admin:raise ValueError('Administrator permission required.')
    if verb in MANAGER and actor not in managers:raise ValueError('Manager permission required.')
def owned(db,task,actor,managers):
    t=db.get(task)
    if actor not in managers and t['owner']!=actor:raise ValueError('Only the assigned editor or a manager can access this task.')
    return t

def overdue(t):return bool(t['due'] and datetime.fromisoformat(t['due'])<now() and t['status'] not in TERMINAL)
def filter_rows(rows,mode,actor):
    if mode=='closed':return [t for t in rows if t['status'] in TERMINAL]
    rows=[t for t in rows if t['status'] not in TERMINAL]
    if mode=='mine':return [t for t in rows if t['owner']==actor]
    if mode=='progress':return [t for t in rows if t['status']=='In Progress']
    if mode=='review':return [t for t in rows if t['status']=='Ready for Review']
    if mode=='overdue':return [t for t in rows if overdue(t)]
    if mode=='paused':return [t for t in rows if t['status'] in ('Paused','Blocked')]
    return rows

def card(db,t,manager,mode,page,detail=False):
    n=t['id']; rev=db.revision(n); status=t['status']; buttons=lambda label,verb,style=None:b(label,verb,n,rev,mode,page,style)
    icon={'In Progress':'▶️','Ready for Review':'📤','Approved':'✅','Cancelled':'✖','Paused':'⏸','Blocked':'⚠️','Revisions Required':'🔁'}.get(status,'📋')
    text=f'{icon} *{short_title(t)}*\nCV-{n} · {person(t["owner"])} · *{t["priority"]}* · {status}'
    shared=sh.info(db,t)
    if shared:
        g,members=shared
        text+=f'\nSV-{g["id"]} · {safe(t["segment"])} · Shared video'
        if manager:text+=' · '+ ' / '.join(person(m['owner']) for m in members)
    text+=f'\n{("⚠ Overdue · " if overdue(t) else "")}{short_due(t)}'
    if t.get('progress_text'):text+=' · '+safe(t['progress_text'])[:300]
    if time_info:=task_time_line(db,t):text+='\n'+time_info
    if t.get('render') and status=='Ready for Review':text+=f'\n<{t["render"].replace("&","&amp;")}|Open render V{t["version"]}>'
    blocks=[p.section(text)]
    if detail and shared:
        blocks.append(ctx('Combined render: '+(person(g['submitter']) if g['submitter'] else 'Either assigned editor')+' · Approval and revisions apply to both parts.'))
        if manager:
            for m in members:
                blocks.append(ctx(f'{person(m["owner"])} · {safe(m["segment"])} · {m["status"]}'+(' · '+safe(m['progress_text'])[:200] if m.get('progress_text') else '')+(' · '+task_time_line(db,m) if task_time_line(db,m) else '')))
        if g['review_thread']:blocks.append(p.section(f'<https://slack.com/archives/{g["review_channel"]}/p{g["review_thread"].replace(chr(46),"")}|Combined review thread>'))
    if detail:
        blocks+=[ctx('Project: '+safe(t['project'])+' · Reviewer: '+person(t.get('reviewer')))]
        if t.get('note'):blocks+=split_sections('Note: '+safe(t['note']))
        if t.get('source'):blocks.append(p.section(f'<{t["source"].replace("&","&amp;")}|Original assignment>'))
        blocks+=split_sections('Original title: '+safe(t['title']))
    act=[]
    if status=='Ready for Review':
        act=[buttons('Approve both' if shared else 'Approve','approve','primary'),buttons('Revise both' if shared else 'Request revisions','revise')] if manager else ([buttons('Update combined render' if shared else 'Update render','submit')] if not shared or not g['submitter'] or g['submitter']==t['owner'] else [])
    elif status not in TERMINAL:
        act=[buttons('Start / Resume','start','primary')] if status!='In Progress' else [buttons('Pause','pause')]
        act += [buttons('Progress','progress')]
        if not shared or manager or not g['submitter'] or g['submitter']==t['owner']:act.append(buttons('Submit combined' if shared else 'Submit render','submit'))
        if detail and status!='Blocked':act.append(buttons('Block','block'))
        if detail and status not in ('Paused','In Progress'):act.append(buttons('Pause','pause'))
    elif manager and detail:act=[buttons('Reopen both' if shared else 'Reopen','reopen')]
    act.append(buttons('History' if detail else 'Details','history' if detail else 'detail'))
    blocks.append(p.actions(*act))
    if detail and manager and status not in TERMINAL:
        blocks.append(p.actions(*[buttons(label,verb) for label,verb in [('Priority','priority'),('Deadline','due'),('Follow-up','followup'),('Reassign','reassign'),('Reviewer','reviewer')] if not shared or verb!='reassign']))
        blocks.append(p.actions(buttons('Publish assignment','publish'),buttons('Cancel both' if shared else 'Cancel task','cancel','danger')))
    return blocks

def build(db,actor,managers,admin,central,intake,status_channel,mode='all',page=0,task=None,notice=''):
    manager=actor in managers; is_admin=actor==admin
    if mode in REPORTS:allowed(mode,actor,managers,admin)
    with db.lock:
        rows=db.rows(None if manager else actor,include_closed=True)
        opened=filter_rows(rows,'all',actor)
        blocks=[header('CineVire · '+('Manager dashboard' if manager else 'My work')),ctx('Private to you · Refresh for latest updates · All times IST')]
        if notice:blocks.append(p.section(safe(notice)[:2000]))
        top=[b('Tasks','nav',mode='all'),b('Refresh','refresh',task=task,mode=mode,page=page)]
        if manager:top+=[b('New task','new',style='primary'),b('Bulk assign','bulk'),b('Shared video','shared')]
        blocks.append(p.actions(*top))
        extra=[b('My tasks','nav',mode='mine'),b('Remind me','remind')]
        if manager:extra.extend([b('Reports','nav',mode='reports'),b('Review queue','nav',mode='proposals')])
        if is_admin:extra.append(b('Settings','nav',mode='settings'))
        blocks.append(p.actions(*extra))
        blocks.append({'type':'divider'})
        if mode in ('detail','history'):
            t=owned(db,task,actor,managers)
            if mode=='detail':blocks+=card(db,t,manager,mode,page,True)
            else:
                blocks.append(p.section('*History · CV-'+str(t['id'])+' · '+short_title(t)+'*'))
                events=db.history(task,actor,manager); events=list(reversed(events)); page=max(0,min(page,max(0,(len(events)-1)//12)))
                for e in events[page*12:page*12+12]:
                    before=json.loads(e['before_json']) if e['before_json'] else {}; after=json.loads(e['after_json']) if e['after_json'] else {}
                    change=' · '+safe(before.get('status'))+' → '+safe(after.get('status')) if before.get('status')!=after.get('status') else ''
                    detail=' · '+safe(after.get('note'))[:200] if after.get('note')!=before.get('note') and after.get('note') else ''
                    blocks.append(p.section(datetime.fromisoformat(e['at']).astimezone(IST).strftime('%d %b %H:%M')+' · '+person(e['actor'])+' · '+safe(e['action'])+change+detail))
                nav(blocks,mode,page,len(events),12,task)
                blocks.append(p.actions(b('Back to details','detail',task)))
            blocks.append(p.actions(b('Back to tasks','nav',mode='all')))
        elif mode=='settings':
            members=sorted(db.allowed()); routes=ops.routes(db)
            blocks+=split_sections(f'*Reminder members* · {len(members)}\n'+(', '.join(person(u) for u in members) or 'None'))
            blocks.append(p.actions(b('Enable reminders','add'),b('Disable reminders','remove')))
            blocks+=split_sections('*Explicit editor routes*\n'+('\n'.join(person(u)+' → '+safe(ch) for u,ch in sorted(routes.items())) or 'None'))
            blocks.append(p.actions(b('Set route','route'),b('Disable route','unroute')));blocks.append(p.actions(b('Enable channel sync','sync_on'),b('Disable channel sync','sync_off')))
            blocks.append(ctx(f'Synced work channels: {len(db.synced())} · Pending notices: {len(db.pending())} · Recent failures: {len(db.failures())}'))
        elif mode=='proposals':
            entries=intake.pending();page=max(0,min(page,max(0,(len(entries)-1)//PAGE)))
            blocks.append(header('Automatic review queue'))
            for e in entries[page*PAGE:page*PAGE+PAGE]:
                q=json.loads(e['proposal']) if e['proposal'] else {};blocks.append(p.section(safe(e['result'])[:500]+'\n'+safe(q.get('action',''))+' '+safe(' | '.join(q.get('args',[])))[:1200]))
                act=[b('Accept','accept',e['key'],mode=mode,page=page,style='primary')] if e['state']=='review' else []
                blocks.append(p.actions(*act,b('Reject','reject',e['key'],mode=mode,page=page)))
            if not entries:blocks.append(p.section('Nothing awaiting confirmation.'))
            nav(blocks,mode,page,len(entries),PAGE)
        elif mode in ('reports','today','week','activity'):
            blocks.append(p.actions(b('Production','nav',mode='reports'),b('Today’s sessions','nav',mode='today'),b('Weekly sessions','nav',mode='week')))
            messages=ops.report(db,'current',now()) if mode in ('reports','activity') else wl.report(db,status_channel(),mode) if status_channel()!='-' else ['Status tracking is disabled.']
            page=max(0,min(page,len(messages)-1));blocks+=split_sections(messages[page]);nav(blocks,mode,page,len(messages),1)
        else:
            if mode not in FILTERS:mode='all'
            selected=filter_rows(rows,mode,actor);page=max(0,min(page,max(0,(len(selected)-1)//PAGE)))
            blocks.append(p.section(f'*{len(opened)} Open*   ·   *{len(filter_rows(rows,"progress",actor))} In progress*   ·   *{len(filter_rows(rows,"review",actor))} Review*   ·   *{len(filter_rows(rows,"overdue",actor))} Overdue*'))
            blocks.append(p.actions(*[b(label,'nav',mode=m) for m,label in [('all','All'),('progress','In progress'),('review','Review'),('overdue','Overdue'),('paused','Paused')]]))
            blocks.append(p.actions(b('Closed tasks','nav',mode='closed')))
            blocks.append(ctx(f'*{FILTERS[mode]}* · {len(selected)} tasks'))
            for t in selected[page*PAGE:page*PAGE+PAGE]:blocks.extend([{'type':'divider'},*card(db,t,manager,mode,page)])
            if not selected:blocks.append(p.section('No matching tasks.'))
            nav(blocks,mode,page,len(selected),PAGE)
        return {'type':'home','blocks':blocks}

def nav(blocks,mode,page,count,size,task=None):
    buttons=[]
    if page:buttons.append(b('Previous','nav',task,mode=mode,page=page-1))
    if (page+1)*size<count:buttons.append(b('Next','nav',task,mode=mode,page=page+1))
    if buttons:blocks.append(p.actions(*buttons))

def deadline_fields(optional=True):
    return [p.input_block('date','Deadline date (IST)',{'type':'datepicker','placeholder':p.plain('Select date')},optional),p.input_block('time','Deadline time (IST; default 7 PM)',{'type':'timepicker','placeholder':p.plain('Select time')},True)]

def form_view(verb,central,task,rev,mode,page):
    if verb=='shared':
        choices=[{'text':p.plain(label),'value':value} for value,label in [('either','Either editor'),('first','Editor 1'),('second','Editor 2')]]
        fields=[p.input_block('project','Project / client'),p.input_block('title','Same video title for both'),p.input_block('owner1','Editor 1',{'type':'users_select'}),p.input_block('part1','Editor 1 timeline',{'initial_value':'First half'}),p.input_block('owner2','Editor 2',{'type':'users_select'}),p.input_block('part2','Editor 2 timeline',{'initial_value':'Second half'}),p.input_block('priority','Priority',p.select_priority()),*deadline_fields(),p.input_block('submitter','Combined render submitted by',{'type':'static_select','options':choices,'initial_option':choices[0]})]
        v={'type':'modal','title':p.plain('Assign shared video'),'submit':p.plain('Assign'),'close':p.plain('Cancel'),'blocks':fields}
    elif verb in ('new','bulk','add','remove','pause','submit','revise','priority','progress','followup'):
        v=p.modal(verb,central,task,rev)
    else:
        labels={'block':'Block task','due':'Change deadline','reassign':'Reassign task','reviewer':'Select reviewer','cancel':'Cancel task','reopen':'Reopen task','route':'Set editor route','unroute':'Disable route','sync_on':'Enable channel sync','sync_off':'Disable channel sync'}
        fields=[p.section(f'*CV-{task}*')] if task else []
        if verb in ('reassign','reviewer','route','unroute'):fields.append(p.input_block('member','Editor / member',{'type':'users_select'}))
        if verb in ('route','sync_on','sync_off'):fields.append(p.input_block('dest','Authorized synced work channel',{'type':'conversations_select','filter':{'include':['public','private'],'exclude_bot_users':True,'exclude_external_shared_channels':True}}))
        elif verb=='due':fields+=deadline_fields()
        elif verb not in ('reviewer','unroute'):fields.append(p.input_block('detail','Reason',{'multiline':True}))
        v={'type':'modal','title':p.plain(labels[verb]),'submit':p.plain('Save'),'close':p.plain('Cancel'),'blocks':fields}
    if verb in ('new','bulk'):
        idx=next(i for i,x in enumerate(v['blocks']) if x.get('block_id')=='due');v['blocks'][idx:idx+1]=deadline_fields()
    v['callback_id']='cvhome_form';v['private_metadata']=json.dumps([verb,central,task,rev,mode,page]);return v

def form_args(view,central):
    verb,_,task,rev,mode,page=json.loads(view['private_metadata']);v={**view,'private_metadata':json.dumps([verb,central,task,rev])}
    def due_value():
        vals=view['state']['values'];date=vals.get('date',{}).get('value',{}).get('selected_date');time=vals.get('time',{}).get('value',{}).get('selected_time')
        if time and not date:raise ValueError('Select a deadline date first.')
        return date+' '+(time or '19:00') if date else 'none'
    if verb=='shared':
        vals=view['state']['values']
        def shared_val(k):
            x=vals.get(k,{}).get('value',{});return x.get('selected_user') or (x.get('selected_option') or {}).get('value') or x.get('value') or ''
        return 'shared',[shared_val(k) for k in ('owner1','owner2','part1','part2','project','title','priority')]+[due_value(),shared_val('submitter')],None,'title'
    if verb in ('new','bulk','add','remove','pause','submit','revise','priority','progress','followup'):
        if verb in ('new','bulk'):
            v['state']={**view['state'],'values':{**view['state']['values'],'due':{'value':{'value':due_value()}}}}
        action,args,_,expected,field=p.read_form(v);return action,args,expected,field
    vals=view['state']['values']
    def val(k):
        x=vals.get(k,{}).get('value',{});return x.get('selected_user') or x.get('selected_conversation') or x.get('value') or ''
    if verb in ('route','unroute'):return verb,[val('member'),val('dest') if verb=='route' else '-'],None,'dest' if verb=='route' else 'member'
    if verb in ('sync_on','sync_off'):return verb,[val('dest')],None,'dest'
    if verb=='due':return verb,[f'CV-{task}',due_value()],rev,'date'
    if verb=='reassign':return verb,[f'CV-{task}',val('member'),val('detail')],rev,'detail'
    if verb=='reviewer':return verb,[f'CV-{task}',val('member')],rev,'member'
    return verb,[f'CV-{task}',val('detail')],rev,'detail'

def install(app,db,admin,managers,central,intake,status_channel,log):
    def publish(client,actor,mode='all',page=0,task=None,notice=''):
        client.views_publish(user_id=actor,view=build(db,actor,managers,admin,central,intake,status_channel,mode,page,task,notice))
    @app.event('app_home_opened')
    def opened(event,client):
        if event.get('tab')!='home':return
        try:publish(client,event['user'])
        except Exception:log.exception('App Home publish failed')
    @app.action(re.compile(r'^cvhome_'))
    def click(ack,body,client):
        ack();actor=body['user']['id'];manager=actor in managers;is_admin=actor==admin
        try:
            verb,task,rev,mode,page=json.loads(body['actions'][0]['value']);allowed(verb,actor,managers,admin)
            if verb in ('nav','refresh'):publish(client,actor,mode,page,task);return
            if verb in ('detail','history'):owned(db,task,actor,managers);publish(client,actor,verb,0,task);return
            if verb in ('accept','reject'):
                result=intake.decide(task,verb=='accept',actor);publish(client,actor,'proposals',notice=result);return
            if verb=='remind':
                if actor not in db.allowed():raise ValueError('You are not on the reminder allowlist.')
                if not ops.route(db,actor,central,managers):raise ValueError('No authorized reminder route. Ask your administrator.')
                db.enqueue('home:'+body['trigger_id'],'checkin',actor);publish(client,actor,notice='Reminder queued.');return
            if task is not None:
                owned(db,task,actor,managers)
                if db.revision(task)!=rev:raise ValueError('Task changed. Refresh and try again.')
            if verb in ({'new','bulk','shared','add','remove','route','unroute','sync_on','sync_off'}|TASK_FORMS):
                client.views_open(trigger_id=body['trigger_id'],view=form_view(verb,central,task,rev,mode,page));return
            if verb=='publish':result=ops.publish(db,task,central,managers,actor)
            elif verb in ('start','approve'):result=db.command('home:'+body['trigger_id'],actor,verb,[f'CV-{task}'],manager,is_admin,central,rev)
            else:raise ValueError('Unknown dashboard action.')
            publish(client,actor,'detail' if task is not None else 'all',task=task,notice=result)
        except ValueError as e:
            publish(client,actor,notice=str(e))
        except Exception:
            log.exception('Home action failed')
            try:publish(client,actor,notice='Action could not be confirmed. Refresh before retrying.')
            except Exception:log.exception('Home refresh failed')
    @app.view('cvhome_form')
    def submitted(ack,body,view,client):
        actor=body['user']['id'];manager=actor in managers;is_admin=actor==admin;field='detail'
        try:
            kind=json.loads(view['private_metadata'])[0];field={'shared':'title','new':'title','bulk':'titles','due':'date','add':'member','remove':'member','route':'dest','unroute':'member','sync_on':'dest','sync_off':'dest','reviewer':'member'}.get(kind,'detail')
            verb,args,rev,field=form_args(view,central);allowed('new' if verb=='assign' else verb,actor,managers,admin)
            if verb in ('route','unroute'):
                if verb=='route' and args[1]==status_channel():raise ValueError('Status log cannot be an editor route.')
                result=ops.set_route(db,args[0],args[1],central,actor,admin)
            elif verb in ('sync_on','sync_off'):
                if args[0] in (central,status_channel()):raise ValueError('Select an editor work channel, not the management or status channel.')
                db.sync_toggle(args[0],verb=='sync_on',actor,is_admin);result='Channel synchronization '+('enabled' if verb=='sync_on' else 'disabled')+'.'
            else:result=db.command('homeform:'+view['id'],actor,verb,args,manager,is_admin,central,rev)
        except ValueError as e:ack(response_action='errors',errors={field:str(e)[:150]});return
        except Exception:log.exception('Home form failed');ack(response_action='errors',errors={field:'Could not confirm save. Refresh before retrying.'});return
        ack(response_action='clear')
        try:publish(client,actor,'settings' if verb in ('route','unroute','add','remove','sync_on','sync_off') else 'all',notice=result)
        except Exception:log.exception('Home refresh failed after successful save')
