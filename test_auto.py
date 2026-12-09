import unittest,time
from tracker import Tracker
from auto_tasks import Intake,due
from delivery import render
class AutoTests(unittest.TestCase):
    def setUp(self):
        self.db=Tracker(':memory:');self.a=Intake(self.db,'UADMIN',{'UADMIN','UMANAGER'},'CREMIND');self.a.enable('CWORK','UEDITOR','Production','live','UADMIN');self.i=0
    def tearDown(self):self.db.db.close()
    def event(self,text,actor='UADMIN',channel='CWORK',thread=None,process=True,**kw):
        self.i+=1;e={'channel':channel,'user':actor,'text':text,'ts':f'{time.time()+self.i:.6f}',**kw}
        if thread:e['thread_ts']=thread
        self.a.receive(e)
        if process:self.a.process()
        return e
    def assign(self):return self.event('Finish the video by 5 PM today')
    def test_auto_and_deadline(self):
        e=self.assign();t=self.db.get(1);self.assertEqual(t['owner'],'UEDITOR');self.assertTrue(t['due'].endswith('11:30:00+00:00'));self.assertTrue(t['source'].endswith(e['ts'].replace('.','')));self.assertEqual(self.db.allowed(),set())
    def test_delivery_allowlist(self):
        self.assign();self.assertTrue(all(render(self.db,n) is None for n in self.db.pending() if n['kind']!='channel_sync'))
    def test_thread(self):
        e=self.assign();self.event('Starting',actor='UEDITOR',thread=e['ts']);self.assertEqual(self.db.get(1)['status'],'In Progress');self.event('Render submitted https://example.com/v1',actor='UEDITOR',thread=e['ts']);self.assertEqual(self.db.get(1)['status'],'Ready for Review');self.event('Approved',thread=e['ts']);self.assertEqual(self.db.get(1)['status'],'Approved')
    def test_editor_not_approve(self):
        e=self.assign();self.event('Render submitted https://example.com/v1',actor='UEDITOR',thread=e['ts']);self.event('Approved',actor='UEDITOR',thread=e['ts']);self.assertEqual(self.db.get(1)['status'],'Ready for Review')
    def test_dedup(self):
        e=self.assign();self.assertFalse(self.a.receive(e));self.a.process();self.assertEqual(len(self.db.rows()),1)
    def test_repeat_assignment_review(self):
        self.assign();self.assign();self.assertEqual(len(self.db.rows()),1);self.assertEqual(self.a.pending()[0]['state'],'review')
    def test_unknown_channel(self):
        self.event('Finish the video',channel='COTHER');self.assertFalse(self.db.rows())
    def test_untrusted_sender(self):
        self.event('Finish the video',actor='UOTHER');self.assertFalse(self.db.rows())
    def test_bot_ignored(self):
        self.event('Finish the video',bot_id='B1');self.assertFalse(self.db.rows())
    def test_review_mode(self):
        self.a.enable('CWORK','UEDITOR','Production','review','UADMIN');e=self.assign();self.assertFalse(self.db.rows());self.a.decide('CWORK:'+e['ts'],True,'UADMIN');self.assertEqual(len(self.db.rows()),1)
    def test_reject(self):
        self.a.enable('CWORK','UEDITOR','Production','review','UADMIN');e=self.assign();self.a.decide('CWORK:'+e['ts'],False,'UADMIN');self.assertFalse(self.db.rows())
    def test_ambiguous_deadline(self):
        self.event('Finish the video tomorrow');self.assertEqual(self.a.pending()[0]['state'],'review');self.assertFalse(self.db.rows())
    def test_shared_requires_mention(self):
        self.a.enable('CWORK','-','Production','live','UADMIN');self.event('Finish the video');self.assertFalse(self.db.rows());self.event('<@UEDITOR> Finish the video');self.assertEqual(len(self.db.rows()),1)
    def test_replacement(self):
        self.assign();self.event('CV-1 started',actor='UEDITOR');self.event('Pause CV-1 for now, finish the urgent short');self.assertEqual(self.db.get(1)['status'],'Paused');self.assertEqual(self.db.get(2)['priority'],'P0')
    def test_disable(self):
        self.event('Finish video',process=False);self.a.disable('CWORK','UADMIN');self.a.process();self.assertFalse(self.db.rows())
    def test_ai_proposal_requires_review(self):
        self.a.ai=lambda *args:{'action':'assign','title':'short edit'};self.event('short edit kar dena');self.assertFalse(self.db.rows());self.assertEqual(self.a.pending()[0]['state'],'review')
    def test_ai_cannot_invent_title(self):
        self.a.ai=lambda *args:{'action':'assign','title':'Fake task'};self.event('ordinary conversation');self.assertFalse(self.db.rows());self.assertFalse(self.a.pending())
    def test_cross_channel_update_rejected(self):
        self.assign();self.a.enable('COTHER','UEDITOR','Other','live','UADMIN');self.event('CV-1 started',actor='UEDITOR',channel='COTHER');self.assertEqual(self.db.get(1)['status'],'Assigned')
    def test_recovered_review(self):
        e={'channel':'CWORK','user':'UADMIN','ts':str(time.time()+1),'text':'Finish video'};self.a.receive(e,True);self.a.process();self.assertFalse(self.db.rows());self.assertEqual(self.a.pending()[0]['state'],'review')
    def test_no_fake_deadline(self):self.assertEqual(due('finish by 5',time.time()),'none')
    def test_greeting_and_assignment(self):
        self.event('Good morning, finish the short');self.assertEqual(len(self.db.rows()),1)
    def test_recovery_after_mutation(self):
        e=self.assign();key='CWORK:'+e['ts'];q={'action':'assign','args':['UEDITOR','Production','Finish the video by 5 PM today','P2','none','-','-']};self.db.db.execute("UPDATE auto_inbox SET state='applying',proposal=? WHERE key=?",(__import__('json').dumps(q),key));self.db.db.commit();self.a.process();self.assertEqual(len(self.db.rows()),1)
    def test_review_alert_restricted(self):
        self.db.command('add','UADMIN','add',['UADMIN'],True,True);self.event('Finish video tomorrow');n=next(n for n in self.db.pending() if n['kind']=='auto_review');self.assertIn('<@UADMIN>',render(self.db,n)[0]);self.db.command('remove','UADMIN','remove',['UADMIN'],True,True);self.assertIsNone(render(self.db,n))
if __name__=='__main__':unittest.main()
