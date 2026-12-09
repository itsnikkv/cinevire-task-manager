"""Private Slack panels. Task data is never broadcast by these controls."""
import json, re
from tracker import local, TERMINAL
from delivery import safe, short_title, short_due, person
from worklog import task_time_line
import shared as sh

def plain(t): return {'type':'plain_text','text':t}
def section(t): return {'type':'section','text':{'type':'mrkdwn','text':t}}
def button(label,verb,task=None,rev=None):
    return {'type':'button','text':plain(label),'action_id':f'cv2_{verb}_{task or 0}', 'value':json.dumps([verb,task,rev])}
def actions(*elements): return {'type':'actions','elements':list(elements)}
def task_buttons(t,rev,manager):
    status=t['status']; n=t['id']; b=lambda label,verb:button(label,verb,n,rev)
    if status=='Ready for Review':
        return [b('Approve','approve'),b('Request revisions','revise')] if manager else [b('Update render','submit')]
    if status in TERMINAL:return []
    out=[]
    if status!='In Progress':out.append(b('Start / Resume','start'))
    if status!='Paused':out.append(b('Pause','pause'))
    out.append(b('Submit render','submit'))
    if status in ('Assigned','In Progress','Revisions Required','Blocked','Paused'):out.append(b('Progress','progress'))
    if manager:out.append(b('Priority','priority'))
    return out

def dashboard(db,actor,manager,admin,channel,page=0,all_tasks=False):
    with db.lock:
        rows=db.rows(None if all_tasks and manager else actor)
        page=max(0,min(page,max(0,(len(rows)-1)//8)))
        blocks=[section('*CineVire Task Manager*\n'+('All open tasks' if all_tasks and manager else 'My open tasks')+f' · {len(rows)} total')]
        top=[button('My tasks','mine'),button('Remind me','remind')]
        if manager:top.extend([button('New task','new'),button('Bulk assign','bulk'),button('All tasks','all')])
        if admin:top.append(button('Reminder members','members'))
        blocks.append(actions(*top))
        for t in rows[page*8:page*8+8]:
            blocks.append({'type':'divider'})
            owner=f' · {person(t["owner"])}' if all_tasks and manager else ''
            blocks.append(section(f'*CV-{t["id"]} · {short_title(t)}*\n{safe(t["project"])} · {t["priority"]} · {t["status"]}{owner}\nDue: {short_due(t)}'+(f' · Progress: {safe(t.get("progress_text"))[:300]}' if t.get('progress_text') else '')+(f' · Render v{t["version"]}' if t['version'] else '')+(f'\n{time_info}' if (time_info:=task_time_line(db,t)) else '')))
            if t.get('shared_id'):blocks.append(section(f'SV-{t["shared_id"]} · {safe(t.get("segment"))} · Shared video'))
            if t['render'] and t['status']=='Ready for Review':blocks.append(section(f'<{t["render"].replace("&","&amp;")}|Open submitted render>'))
            b=task_buttons(t,db.revision(t['id']),manager)
            if b:blocks.append(actions(*b))
            if manager and t['status'] not in TERMINAL:blocks.append(actions(button('Follow-up interval','followup',t['id'],db.revision(t['id']))))
        nav=[]
        mode='all' if all_tasks and manager else 'mine'
        if page:nav.append(button('Previous',mode,page-1))
        if (page+1)*8<len(rows):nav.append(button('Next',mode,page+1))
        if nav:blocks.append(actions(*nav))
        if not rows:blocks.append(section('No open tasks.'))
        return blocks

def input_block(k,label,element=None,optional=False):
    return {'type':'input','block_id':k,'label':plain(label),'optional':optional,'element':{'type':'plain_text_input','action_id':'value',**(element or {})}}
def select_priority():
    return {'type':'static_select','action_id':'value','options':[{'text':plain(l),'value':p} for p,l in [('P0','P0 — Urgent'),('P1','P1 — High'),('P2','P2 — Normal'),('P3','P3 — Low')]],'initial_option':{'text':plain('P2 — Normal'),'value':'P2'}}
def modal(verb,channel,task=None,rev=None):
    if verb=='new':
        title='Assign task'; fields=[input_block('owner','Assign to',{'type':'users_select'}),input_block('project','Project / client'),input_block('title','Task title'),input_block('priority','Priority',select_priority()),input_block('due','Deadline (IST)',{'placeholder':plain('YYYY-MM-DD HH:MM; blank = none')},True),input_block('source','Source message link',None,True),input_block('pause','Task to pause (optional)',{'placeholder':plain('CV-123')},True)]
    elif verb=='bulk':
        title='Bulk assign'; fields=[input_block('owner','Assign to',{'type':'users_select'}),input_block('project','Project / client'),input_block('titles','Task titles (one per line)',{'multiline':True,'max_length':3000,'placeholder':plain('TBSB0066 - Video title\nTBSB0067 - Video title')}),input_block('priority','Priority for all tasks',select_priority()),input_block('due','Deadline for all (IST)',{'placeholder':plain('YYYY-MM-DD HH:MM; blank = none')},True)]
    elif verb in ('add','remove'):
        title='Enable reminders' if verb=='add' else 'Disable reminders'; fields=[input_block('member','Member',{'type':'users_select'})]
    else:
        title={'pause':'Pause task','submit':'Submit render','revise':'Request revisions','priority':'Change priority','progress':'Record progress','followup':'Follow-up interval'}[verb]
        fields=[section(f'*CV-{task}*')]
        if verb=='submit':fields.append(input_block('detail','Render URL'))
        elif verb=='followup':fields.append(input_block('detail','Minutes, off or default',{'placeholder':plain('30')}))
        elif verb=='progress':fields.append(input_block('detail','Progress and estimated finish',{'placeholder':plain('50% — ETA 5 PM'),'multiline':True}))
        else:
            if verb=='priority':fields.append(input_block('priority','New priority',select_priority()))
            fields.append(input_block('detail','Reason / feedback',{'multiline':True}))
    return {'type':'modal','callback_id':'cv2_form','private_metadata':json.dumps([verb,channel,task,rev]),'title':plain(title),'submit':plain('Save'),'close':plain('Cancel'),'blocks':fields}
def read_form(view):
    verb,channel,task,rev=json.loads(view['private_metadata']); vals=view['state']['values']
    def val(k):
        v=vals.get(k,{}).get('value',{}); return v.get('selected_user') or (v.get('selected_option') or {}).get('value') or v.get('value') or ''
    if verb=='new':return 'assign',[val('owner'),val('project'),val('title'),val('priority'),val('due') or 'none',val('source') or '-',val('pause') or '-'],channel,None,'title'
    if verb=='bulk':return 'bulk',[val('owner'),val('project'),val('titles'),val('priority'),val('due') or 'none'],channel,None,'titles'
    if verb in ('add','remove'):return verb,[val('member')],channel,None,'member'
    return verb,[f'CV-{task}']+([val('priority')] if verb=='priority' else [])+[val('detail')],channel,rev,'detail'

def member_panel(db):
    people=', '.join(sorted(db.allowed())) or 'None — no one receives reminders.'
    return [section('*Reminder allowlist*\n'+safe(people)),actions(button('Add member','add'),button('Remove member','remove'),button('Back to tasks','mine'))]

def install(app,db,admin_id,managers,log):
    @app.action(re.compile(r'^cv2_'))
    def action(ack,body,client,respond):
        ack(); actor=body['user']['id']; manager=actor in managers; admin=actor==admin_id
        channel=(body.get('channel') or {}).get('id',''); a=body['actions'][0]
        try:
            verb,task,rev=json.loads(a['value'])
            if verb in ('mine','all'):
                if verb=='all' and not manager:raise ValueError('Manager permission required.')
                respond(text='Task dashboard',blocks=dashboard(db,actor,manager,admin,channel,task or 0,verb=='all'),replace_original=True,response_type='ephemeral');return
            if verb=='members':
                if not admin:raise ValueError('Admin permission required.')
                respond(text='Reminder members',blocks=member_panel(db),replace_original=True,response_type='ephemeral');return
            if verb=='remind':
                if actor not in db.allowed():raise ValueError('You are not on the reminder allowlist.')
                db.enqueue('ui:'+body['trigger_id'],'checkin',actor);respond(text='Queue requested.',replace_original=False,response_type='ephemeral');return
            if verb in ('new','bulk','priority','revise','approve','followup') and not manager:raise ValueError('Manager permission required.')
            if verb in ('add','remove') and not admin:raise ValueError('Admin permission required.')
            if task is not None:
                t=db.get(task)
                if not manager and actor!=t['owner']:raise ValueError('Only the owner or manager can change this task.')
                if db.revision(task)!=rev:raise ValueError('Task changed. Open /cv-task again.')
            if verb in ('start','approve'):
                result=db.command('ui:'+body['trigger_id'],actor,verb,[f'CV-{task}'],manager,admin,channel,rev)
                respond(text=safe(result),blocks=[section(safe(result))]+dashboard(db,actor,manager,admin,channel),replace_original=True,response_type='ephemeral');return
            if verb not in ('new','bulk','add','remove','pause','submit','revise','priority','progress','followup'):raise ValueError('Unknown action.')
            client.views_open(trigger_id=body['trigger_id'],view=modal(verb,channel,task,rev))
        except ValueError as e:respond(text=safe(str(e)),replace_original=False,response_type='ephemeral')
        except Exception:log.exception('Panel action failed');respond(text='Action failed. Check /cv-task before retrying.',replace_original=False,response_type='ephemeral')
    @app.view('cv2_form')
    def form(ack,body,view):
        actor=body['user']['id'];manager=actor in managers;admin=actor==admin_id; field='detail'
        try:
            verb,args,channel,rev,field=read_form(view)
            result=db.command('form:'+view['id'],actor,verb,args,manager,admin,channel,rev)
            ack(response_action='update',view={'type':'modal','title':plain('Task Manager'),'close':plain('Done'),'blocks':[section(safe(result)),section('Open `/cv-task` to refresh your task dashboard.')]})
        except ValueError as e:ack(response_action='errors',errors={field:str(e)[:150]})
        except Exception:log.exception('Form failed');ack(response_action='errors',errors={field:'Could not save. Check your dashboard before retrying.'})
