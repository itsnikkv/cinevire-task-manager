import unittest, logging, json
from unittest.mock import Mock
from tracker import Tracker
from auto_tasks import Intake
import home, operations as ops, worklog as wl

class FakeApp:
    def __init__(self):self.handlers={}
    def register(self,name):
        def deco(fn):self.handlers[name]=fn;return fn
        return deco
    def event(self,name):return self.register(name)
    def action(self,pattern):return self.register('action')
    def view(self,name):return self.register(name)

class HomeTests(unittest.TestCase):
    def setUp(self):
        self.db=Tracker(':memory:');self.addCleanup(self.db.db.close)
        self.admin='UADMIN';self.mgr='UMGR';self.editor='UEDITOR';self.other='UOTHER';self.central='CREMIND';self.status='CSTATUS';self.managers={self.admin,self.mgr}
        self.intake=Intake(self.db,self.admin,self.managers,self.central);ops.init(self.db,self.central,self.managers);wl.init(self.db,True);self.db.worklog_active_channel=lambda:self.status
        for u,c in [(self.editor,'CEDITOR'),(self.other,'COTHER')]:
            self.db.sync_toggle(c,True,self.admin,True);ops.set_route(self.db,u,c,self.central,self.admin,self.admin)
        self.app=FakeApp();home.install(self.app,self.db,self.admin,self.managers,self.central,self.intake,lambda:self.status,logging.getLogger('test-home'));self.client=Mock();self.i=0
    def cmd(self,verb,args,actor=None):
        self.i+=1;actor=actor or self.admin;return self.db.command(str(self.i),actor,verb,args,actor in self.managers,actor==self.admin,self.central)
    def assign(self,title='SECRET TASK',owner=None):return self.cmd('assign',[owner or self.editor,'Production',title,'P0','none'])
    def view(self,actor,mode='all',page=0,task=None):return home.build(self.db,actor,self.managers,self.admin,self.central,self.intake,lambda:self.status,mode,page,task)
    def click(self,actor,verb,task=None,rev=None,mode='all',page=0):
        self.i+=1;ack=Mock();self.app.handlers['action'](ack,{'user':{'id':actor},'trigger_id':'trigger'+str(self.i),'actions':[{'value':json.dumps([verb,task,rev,mode,page])}]},self.client);ack.assert_called_once();return self.client
    def submit(self,actor,verb,values,task=None,rev=None):
        self.i+=1;view=home.form_view(verb,self.central,task,rev,'all',0);view['id']='V'+str(self.i);view['state']={'values':{k:{'value':v} for k,v in values.items()}};ack=Mock();self.app.handlers['cvhome_form'](ack,{'user':{'id':actor}},view,self.client);return ack
    def test_private_editor_dashboard(self):
        self.assign();self.assign('OTHER TASK',self.other);v=str(self.view(self.editor));self.assertIn('SECRET TASK',v);self.assertNotIn('OTHER TASK',v);self.assertNotIn('New task',v);self.assertNotIn('Settings',v)
    def test_manager_dashboard(self):
        self.assign();self.assign('OTHER TASK',self.other);v=str(self.view(self.mgr));self.assertIn('SECRET TASK',v);self.assertIn('OTHER TASK',v);self.assertIn('Bulk assign',v);self.assertNotIn('Settings',v)
    def test_admin_settings(self):self.assertIn('Enable channel sync',str(self.view(self.admin,'settings')))
    def test_editor_forbidden_reports_and_settings(self):
        for mode in ['reports','today','week','settings','proposals']:
            with self.assertRaises(ValueError):self.view(self.editor,mode)
    def test_direct_task_access(self):
        self.assign();self.assertRaises(ValueError,self.view,self.other,'detail',0,1);self.assertRaises(ValueError,self.view,self.other,'history',0,1)
    def test_unique_action_ids_and_limits(self):
        for i in range(15):self.assign('Task '+str(i))
        v=self.view(self.admin);ids=[e['action_id'] for block in v['blocks'] for e in block.get('elements',[]) if e.get('type')=='button'];self.assertEqual(len(ids),len(set(ids)));self.assertLessEqual(len(v['blocks']),100);self.assertTrue(all(len(x.get('elements',[]))<=25 for x in v['blocks']));self.assertIn('Next',str(v));self.assertIn('Previous',str(self.view(self.admin,page=1)))
    def test_home_open(self):
        self.app.handlers['app_home_opened']({'user':self.editor,'tab':'home'},self.client);self.assertEqual(self.client.views_publish.call_args.kwargs['user_id'],self.editor)
    def test_manager_assign_home_routing(self):
        ack=self.submit(self.mgr,'new',{'owner':{'selected_user':self.editor},'project':{'value':'P'},'title':{'value':'Task'},'priority':{'selected_option':{'value':'P1'}},'date':{'selected_date':'2026-12-10'}});ack.assert_called_once_with(response_action='clear');self.assertEqual(self.db.get(1)['due'],'2026-12-10T13:30:00+00:00');n=next(n for n in self.db.pending() if n['kind']=='channel_sync');self.assertEqual(ops.delivery(self.db,n,self.central,self.managers)[0],'CEDITOR')
    def test_editor_forged_assign_rejected(self):
        ack=self.submit(self.editor,'new',{'owner':{'selected_user':self.other},'project':{'value':'P'},'title':{'value':'Task'},'priority':{'selected_option':{'value':'P1'}}});self.assertEqual(ack.call_args.kwargs['response_action'],'errors');self.assertEqual(self.db.rows(),[])
    def test_editor_start_own_task(self):
        self.assign();self.click(self.editor,'start',1,self.db.revision(1));self.assertEqual(self.db.get(1)['status'],'In Progress')
    def test_editor_cannot_start_other_task(self):
        self.assign();self.click(self.other,'start',1,self.db.revision(1));self.assertEqual(self.db.get(1)['status'],'Assigned');self.assertNotIn('SECRET TASK',str(self.client.views_publish.call_args.kwargs['view']))
    def test_stale_button(self):
        self.assign();rev=self.db.revision(1);self.cmd('start',['CV-1']);self.click(self.editor,'pause',1,rev);self.client.views_open.assert_not_called()
    def test_editor_cannot_approve(self):
        self.assign();self.cmd('submit',['CV-1','https://example.com/render'],self.editor);self.click(self.editor,'approve',1,self.db.revision(1));self.assertEqual(self.db.get(1)['status'],'Ready for Review')
    def test_manager_approve(self):
        self.assign();self.cmd('submit',['CV-1','https://example.com/render'],self.editor);self.click(self.mgr,'approve',1,self.db.revision(1));self.assertEqual(self.db.get(1)['status'],'Approved');self.assertIn('SECRET TASK',str(self.view(self.mgr,'closed')))
    def test_editor_progress_modal(self):
        self.assign();ack=self.submit(self.editor,'progress',{'detail':{'value':'40% — ETA 6 PM'}},1,self.db.revision(1));ack.assert_called_once_with(response_action='clear');self.assertEqual(self.db.get(1)['progress_text'],'40% — ETA 6 PM')
    def test_remind_allowlist(self):
        self.click(self.editor,'remind');self.assertFalse(self.db.pending());self.cmd('add',[self.editor]);self.click(self.editor,'remind');self.assertTrue(any(n['kind']=='checkin' for n in self.db.pending()))
    def test_admin_route_protected(self):
        ack=self.submit(self.mgr,'route',{'member':{'selected_user':self.editor},'dest':{'selected_conversation':'COTHER'}});self.assertEqual(ack.call_args.kwargs['response_action'],'errors');self.assertEqual(ops.routes(self.db)[self.editor],'CEDITOR')
    def test_admin_sync_rejects_status(self):
        ack=self.submit(self.admin,'sync_on',{'dest':{'selected_conversation':self.status}});self.assertEqual(ack.call_args.kwargs['response_action'],'errors');self.assertNotIn(self.status,self.db.synced())
    def test_due_picker_missing_date(self):
        self.assign();ack=self.submit(self.mgr,'due',{'time':{'selected_time':'18:30'}},1,self.db.revision(1));self.assertEqual(ack.call_args.kwargs['response_action'],'errors');self.assertIsNone(self.db.get(1)['due'])
    def test_reassign_routes_to_new_owner(self):
        self.assign();self.submit(self.mgr,'reassign',{'member':{'selected_user':self.other},'detail':{'value':'Workload'}},1,self.db.revision(1));self.assertEqual(self.db.get(1)['owner'],self.other)
        sync=[n for n in self.db.pending() if n['kind']=='channel_sync'];self.assertIsNone(ops.delivery(self.db,sync[0],self.central,self.managers));self.assertEqual(ops.delivery(self.db,sync[-1],self.central,self.managers)[0],'COTHER')
    def test_reassign_without_route_not_old_channel(self):
        self.assign();self.cmd('reassign',['CV-1','UUNKNOWN','workload']);self.assertTrue(all(ops.delivery(self.db,n,self.central,self.managers) is None for n in self.db.pending() if n['kind']=='channel_sync'))
    def test_reports_and_history(self):
        self.assign();self.assertIn('Management current report',str(self.view(self.mgr,'reports')));self.assertIn('Work session today report',str(self.view(self.mgr,'today')));self.assertIn('Assigned',str(self.view(self.editor,'history',task=1)))
    def test_bulk_from_home(self):
        ack=self.submit(self.mgr,'bulk',{'owner':{'selected_user':self.editor},'project':{'value':'P'},'titles':{'value':'One\nTwo'},'priority':{'selected_option':{'value':'P2'}}});ack.assert_called_once_with(response_action='clear');self.assertEqual(len(self.db.rows()),2)
