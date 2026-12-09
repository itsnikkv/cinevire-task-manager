import unittest, logging
from unittest.mock import Mock, patch
from datetime import timedelta
from tracker import Tracker, now
from auto_tasks import Intake
import operations as ops, worklog as wl, shared as sh, home
from test_home import FakeApp

class SharedTests(unittest.TestCase):
    def setUp(self):
        self.db=Tracker(':memory:');self.addCleanup(self.db.db.close)
        self.admin='UADMIN';self.a='URAHUL';self.b='USURAJ';self.ch='CREVIEW';self.central='CREMIND';self.managers={self.admin};self.status='CSTATUS';self.i=0
        self.dt=now().replace(microsecond=0);self.addCleanup(patch.stopall)
        for module in ['tracker','shared','worklog']:
            patch(module+'.now',side_effect=lambda:self.dt).start()
        self.intake=Intake(self.db,self.admin,self.managers,self.central);ops.init(self.db,self.central,self.managers);wl.init(self.db,True);self.db.worklog_active_channel=lambda:self.status
        for u,c in [(self.a,'CRAHUL'),(self.b,'CSURAJ')]:
            self.db.sync_toggle(c,True,self.admin,True);ops.set_route(self.db,u,c,self.central,self.admin,self.admin)
        self.args=[self.a,self.b,'First half','Second half','Production','TBL0099 - Long Video','P1','none','either']
    def cmd(self,verb,args,actor=None):
        self.i+=1;actor=actor or self.admin
        return self.db.command('test:'+str(self.i),actor,verb,args,actor in self.managers,actor==self.admin,self.central)
    def create(self,submitter='either'):
        self.args[-1]=submitter;self.cmd('shared',self.args)
    def event(self,text,actor=None,root=None,minutes=1):
        self.dt+=timedelta(minutes=minutes);e={'channel':self.ch,'user':actor or self.a,'text':text,'ts':f'{self.dt.timestamp():.6f}'}
        if root:e['thread_ts']=root
        return e
    def thread(self,title='TBL0099 - Long Video - Thread :thread:'):
        e=self.event(title);sh.receive(self.db,e,self.ch,self.managers);return e['ts']
    def reply(self,root,text='<https://f.io/render1|Video V1>',actor=None):
        e=self.event(text,actor,root);return sh.receive(self.db,e,self.ch,self.managers),e
    def statuses(self):return [self.db.get(n)['status'] for n in (1,2)]
    def test_distinct_tasks_and_routes(self):
        self.create();t1,t2=[self.db.get(n) for n in (1,2)];self.assertEqual(t1['title'],t2['title']);self.assertEqual(t1['shared_id'],t2['shared_id']);self.assertNotEqual(t1['segment'],t2['segment']);sync=[ops.delivery(self.db,n,self.central,self.managers) for n in self.db.pending() if n['kind']=='channel_sync'];self.assertEqual([x[0] for x in sync],['CRAHUL','CSURAJ']);self.assertIn('First half',sync[0][1][0]);self.assertFalse(self.db.allowed());self.assertNotIn('<@',str(sync))
    def test_duplicate_and_invalid_creation_atomic(self):
        self.args[1]=self.a;self.assertRaises(ValueError,self.create);self.assertEqual(self.db.rows(),[]);self.args[1]=self.b;self.create();self.assertRaises(ValueError,self.create);self.assertEqual(len(self.db.rows()),2)
    def test_no_editor_creation(self):self.assertRaises(ValueError,self.cmd,'shared',self.args,self.a)
    def test_missing_route(self):
        ops.set_route(self.db,self.b,'-',self.central,self.admin,self.admin);self.assertRaises(ValueError,self.create);self.assertEqual(self.db.rows(),[])
    def test_same_title_sessions_and_progress_separate(self):
        self.create();self.dt+=timedelta(minutes=1)
        for actor,suffix in [(self.a,'RD'),(self.b,'SJ')]:
            self.dt+=timedelta(seconds=1)
            wl.receive(self.db,self.status,{'channel':self.status,'user':actor,'ts':str(self.dt.timestamp()),'text':'Entering V1_TBL0099 - Long Video_'+suffix})
        self.assertEqual(self.statuses(),['In Progress','In Progress']);self.cmd('progress',['CV-1','50% — ETA 5 PM'],self.a);self.assertEqual(self.db.get(2)['progress_text'],'');self.dt+=timedelta(minutes=30)
        wl.receive(self.db,self.status,{'channel':self.status,'user':self.a,'ts':str(self.dt.timestamp()),'text':'Exiting V1_TBL0099 - Long Video_RD'});self.assertEqual(self.statuses(),['Paused','In Progress']);self.assertEqual(wl.task_metrics(self.db,self.db.get(1))['closed'],(30*60+1)*1000000)
    def test_one_reply_updates_both(self):
        self.create();root=self.thread();result,e=self.reply(root,actor=self.b);self.assertTrue(result);self.assertEqual(self.statuses(),['Ready for Review']*2);self.assertEqual(self.db.get(1)['render'],self.db.get(2)['render']);self.assertEqual(self.db.get(2)['version'],1);self.assertEqual(sh.info(self.db,self.db.get(1))[0]['review_thread'],root);sh.receive(self.db,e,self.ch,self.managers);self.reply(root);self.assertEqual(self.db.get(1)['version'],1)
    def test_single_combined_manager_notice(self):
        self.create();root=self.thread();self.reply(root);messages=[ops.delivery(self.db,n,self.central,self.managers)[1][0] for n in self.db.pending() if n['kind']=='manager_event'];self.assertEqual(sum('Combined render ready' in m for m in messages),1)
    def test_revision_and_approval_both(self):
        self.create();root=self.thread();self.reply(root);self.cmd('revise',['CV-2','Fix title']);self.assertEqual(self.statuses(),['Revisions Required']*2);self.reply(root,'https://f.io/render2');self.assertEqual(self.db.get(1)['version'],2);self.cmd('approve',['CV-1']);self.assertEqual(self.statuses(),['Approved']*2);self.reply(root,'https://f.io/render3');self.assertEqual(self.db.get(1)['version'],2)
    def test_designated_submitter(self):
        self.create('second');root=self.thread();self.reply(root,actor=self.a);self.assertEqual(self.statuses(),['Assigned']*2);self.assertRaises(ValueError,self.cmd,'submit',['CV-1','https://f.io/render1'],self.a);self.reply(root,actor=self.b);self.assertEqual(self.statuses(),['Ready for Review']*2)
    def test_no_manager_feedback_or_outsider(self):
        self.create();root=self.thread();self.reply(root,actor=self.admin);self.reply(root,actor='UOTHER');self.assertEqual(self.statuses(),['Assigned']*2)
    def test_unrelated_thread_and_multiple_links(self):
        self.create();root=self.thread('TBL0001 - Other - Thread :thread:');self.assertFalse(self.reply(root)[0]);root=self.thread();self.reply(root,'https://f.io/a https://f.io/b');self.assertEqual(self.statuses(),['Assigned']*2)
    def test_new_thread_conflict(self):
        self.create();root=self.thread();self.reply(root);root2=self.thread();self.reply(root2,'https://f.io/render2');self.assertEqual(self.db.get(1)['version'],1)
    def test_title_without_code(self):
        self.args[5]='Investor DNA';self.create();self.reply(self.thread('Investor DNA - Thread :thread:'));self.assertEqual(self.statuses(),['Ready for Review']*2)
    def test_fetch_existing_thread(self):
        self.create();root=self.event('old root')['ts'];e=self.event('https://f.io/render1',root=root);client=Mock();client.conversations_history.return_value={'messages':[{'ts':root,'text':'TBL0099 - Long Video - Thread :thread:'}]};self.assertTrue(sh.receive(self.db,e,self.ch,self.managers,client));self.assertEqual(self.statuses(),['Ready for Review']*2)
    def test_manual_submit_cancel_reopen(self):
        self.create();self.cmd('submit',['CV-2','https://example.com/combined'],self.b);self.assertEqual(self.statuses(),['Ready for Review']*2);self.cmd('cancel',['CV-1','Cancelled']);self.assertEqual(self.statuses(),['Cancelled']*2);self.cmd('reopen',['CV-2','Reopen']);self.assertEqual(self.statuses(),['Assigned']*2)
    def test_no_new_duplicate_or_reassign(self):
        self.create();self.assertRaises(ValueError,self.cmd,'assign',[self.a,'Production','TBL0099 - Another title','P1','none']);self.assertRaises(ValueError,self.cmd,'reassign',['CV-1',self.b,'switch'])
    def test_thread_lookup_error_alert(self):
        self.create();root=self.event('Unknown thread')['ts'];e=self.event('https://f.io/render1',root=root);client=Mock();client.conversations_history.side_effect=RuntimeError('rate limited');self.assertTrue(sh.receive(self.db,e,self.ch,self.managers,client));self.assertEqual(self.statuses(),['Assigned']*2);n=next(x for x in self.db.pending() if x['kind']=='shared_review_alert');dest,msg=ops.delivery(self.db,n,self.central,self.managers);self.assertEqual(dest,self.central);self.assertIn('Could not read',msg[0]);self.assertNotIn('<@',msg[0])
    def test_home_form_and_button(self):
        app=FakeApp();client=Mock();home.install(app,self.db,self.admin,self.managers,self.central,self.intake,lambda:self.status,logging.getLogger('test-shared'))
        self.assertIn('Shared video',str(home.build(self.db,self.admin,self.managers,self.admin,self.central,self.intake,lambda:self.status)))
        v=home.form_view('shared',self.central,None,None,'all',0);v['id']='VIEW1';v['state']={'values':{k:{'value':x} for k,x in {'owner1':{'selected_user':self.a},'owner2':{'selected_user':self.b},'part1':{'value':'First half'},'part2':{'value':'Second half'},'project':{'value':'Production'},'title':{'value':'TBL0099 - Long Video'},'priority':{'selected_option':{'value':'P1'}},'submitter':{'selected_option':{'value':'either'}}}.items()}};ack=Mock();app.handlers['cvhome_form'](ack,{'user':{'id':self.admin}},v,client);ack.assert_called_once_with(response_action='clear');self.assertEqual(len(self.db.rows()),2);self.reply(self.thread());self.assertIn('Approve both',str(home.build(self.db,self.admin,self.managers,self.admin,self.central,self.intake,lambda:self.status)));editor=str(home.build(self.db,self.a,self.managers,self.admin,self.central,self.intake,lambda:self.status));self.assertIn('First half',editor);self.assertNotIn('Second half',editor)
