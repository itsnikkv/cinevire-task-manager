import unittest, tempfile, os
from tracker import Tracker
from delivery import render
from panels import dashboard, modal, read_form
class V2(unittest.TestCase):
    def setUp(self):self.db=Tracker(':memory:');self.k=0
    def tearDown(self):self.db.db.close()
    def call(self,v,a,actor='UADMIN',channel='CWORK',expected=None):
        self.k+=1;return self.db.command(str(self.k),actor,v,a,actor=='UADMIN',actor=='UADMIN',channel,expected)
    def assign(self,channel='CWORK'):return self.call('assign',['UEDITOR','Project','Task','P2','none'],channel=channel)
    def sync(self):return [x for x in self.db.pending() if x['kind']=='channel_sync']
    def test_opt_in_and_origin(self):
        self.assign();self.assertEqual(self.sync(),[])
        self.db.sync_toggle('CWORK',True,'UADMIN',True);self.assign();self.call('start',['CV-2'],'UEDITOR','COTHER')
        self.assertEqual([self.db.sync_message(x)[0] for x in self.sync()],['CWORK','CWORK']);self.assertEqual([self.db.sync_message(x)[1]['status'] for x in self.sync()],['Assigned','In Progress'])
    def test_no_reminders_to_unlisted(self):
        self.db.sync_toggle('CWORK',True,'UADMIN',True);self.assign()
        self.assertIsNone(render(self.db,next(x for x in self.db.pending() if x['kind']=='assignment')))
        self.assertEqual(self.db.allowed(),set())
    def test_disable_cancels_queued(self):
        self.db.sync_toggle('CWORK',True,'UADMIN',True);self.assign();n=self.sync()[0];self.db.sync_toggle('CWORK',False,'UADMIN',True);self.assertFalse(self.sync());self.assertIsNone(self.db.sync_message(n))
    def test_admin_only(self):
        with self.assertRaises(ValueError):self.db.sync_toggle('CWORK',True,'UEDITOR')
    def test_no_cross_channel_bind(self):
        self.db.sync_toggle('CWORK',True,'UADMIN',True);self.db.sync_toggle('COTHER',True,'UADMIN',True);self.assign()
        with self.assertRaises(ValueError):self.db.bind('CV-1','COTHER','UADMIN',True)
    def test_stale_button_rejected(self):
        self.assign();r=self.db.revision(1);self.call('start',['CV-1'],'UEDITOR',expected=r)
        with self.assertRaises(ValueError):self.call('pause',['CV-1','x'],'UEDITOR',expected=r)
    def test_noop_no_new_audit(self):
        self.assign();self.call('start',['CV-1'],'UEDITOR');r=self.db.revision(1);self.call('start',['CV-1'],'UEDITOR');self.assertEqual(r,self.db.revision(1))
    def test_dashboard_privacy(self):
        self.assign();self.assertNotIn('CV-1',str(dashboard(self.db,'UOTHER',False,False,'CWORK',all_tasks=True)));self.assertIn('CV-1',str(dashboard(self.db,'UEDITOR',False,False,'CWORK')))
    def test_modal_fields(self):
        view=modal('new','CWORK');view['state']={'values':{'owner':{'value':{'selected_user':'UEDITOR'}},'title':{'value':{'value':'Test'}},'project':{'value':{'value':'Project'}},'priority':{'value':{'selected_option':{'value':'P2'}}}}};v,args,ch,rev,field=read_form(view);self.assertEqual((v,args,ch),('assign',['UEDITOR','Project','Test','P2','none','-','-'],'CWORK'))
    def test_old_database_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            p=os.path.join(d,'x.db');old=Tracker(p);old.command('a','UADMIN','add',['UEDITOR'],True,True);old.command('b','UADMIN','assign',['UEDITOR','P','T','P2','none'],True,True);old.db.execute('DROP TABLE sync_payload');old.db.execute('DROP TABLE task_channels');old.db.execute('DROP TABLE sync_channels');old.db.commit();old.db.close();new=Tracker(p);self.assertEqual(new.allowed(),{'UEDITOR'});self.assertEqual(new.get(1)['title'],'T');self.assertEqual(new.synced(),set());new.db.close()
