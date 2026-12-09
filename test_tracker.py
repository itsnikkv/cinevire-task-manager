import unittest
from datetime import datetime, timezone
from tracker import Tracker, IST
from delivery import render, schedule, safe

class Tests(unittest.TestCase):
    def setUp(self): self.db=Tracker(':memory:');self.i=0
    def call(self,verb,args,actor='UADMIN',key=None):
        self.i+=1;return self.db.command(key or str(self.i),actor,verb,args,actor=='UADMIN',actor=='UADMIN')
    def assign(self,owner='UEDITOR',p='P2',pause=None):
        return self.call('assign',[owner,'Any Client','Video 1',p,'2026-12-10 18:00','-',pause or '-'])
    def test_empty_allowlist(self):
        self.assign(); self.assertIsNone(render(self.db,self.db.pending()[0]))
        schedule(self.db,datetime(2026,12,10,10,15,tzinfo=IST));self.assertEqual(len(self.db.pending()),1)
    def test_only_manual_recipients(self):
        self.call('add',['UEDITOR']);self.assign();self.assign('UOTHER')
        out=[render(self.db,n) for n in self.db.pending()]
        self.assertIn('<@UEDITOR>',out[0][0]);self.assertIsNone(out[1]);self.assertNotIn('UOTHER',out[0][0])
        self.call('remove',['UEDITOR']);self.assertIsNone(render(self.db,{'user_id':'UEDITOR','task_id':1,'kind':'assignment'}));self.assertEqual(len(self.db.rows()),2)
    def test_permissions(self):
        self.assign()
        for verb,args,actor in [('add',['UOTHER'],'UEDITOR'),('approve',['CV-1'],'UEDITOR'),('start',['CV-1'],'UOTHER'),('assign',['UEDITOR','a','b','P1','none'],'UEDITOR')]:
            with self.assertRaises(ValueError):self.call(verb,args,actor)
    def test_priority_and_resume(self):
        self.call('add',['UEDITOR']);self.assign();self.call('start',['CV-1'],'UEDITOR');self.assign(p='P0',pause='CV-1')
        self.assertEqual(self.db.get(1)['status'],'Paused');self.assertEqual(self.db.get(2)['status'],'Assigned')
        self.call('submit',['CV-2','https://example.com/render'],'UEDITOR');self.call('approve',['CV-2']);self.assertEqual(self.db.get(1)['status'],'Paused');self.assertTrue(any(n['kind']=='resume' for n in self.db.pending()))
    def test_atomic_pause_validation(self):
        self.assign();self.call('start',['CV-1'],'UEDITOR')
        with self.assertRaises(ValueError):self.assign(p='P3',pause='CV-1')
        self.assertEqual(len(self.db.rows()),1);self.assertEqual(self.db.get(1)['status'],'In Progress')
    def test_review_versions_and_history(self):
        self.assign();self.call('submit',['CV-1','https://example.com/v1'],'UEDITOR');self.assertEqual(self.db.get(1)['status'],'Ready for Review')
        self.call('revise',['CV-1','Change font']);self.call('submit',['CV-1','https://example.com/v2'],'UEDITOR');self.call('approve',['CV-1'])
        self.assertEqual(self.db.get(1)['version'],2);self.assertEqual(self.db.get(1)['status'],'Approved');self.assertEqual(len(self.db.history(1,'UEDITOR')),5)
    def test_duplicate_command_and_schedule(self):
        args=['UEDITOR','client','task','P1','none'];self.call('assign',args,key='same');self.call('assign',args,key='same');self.assertEqual(len(self.db.rows()),1)
        self.call('add',['UEDITOR']);t=datetime(2026,12,10,10,15,tzinfo=IST);schedule(self.db,t);schedule(self.db,t);self.assertEqual(sum(n['kind']=='morning' for n in self.db.pending()),1)
    def test_sunday(self):
        self.call('add',['UEDITOR']);schedule(self.db,datetime(2026,12,13,10,15,tzinfo=IST));self.assertFalse(self.db.pending())
    def test_review_allowlist(self):
        self.assign();self.call('reviewer',['CV-1','UREVIEWER']);self.call('submit',['CV-1','https://example.com/v1'],'UEDITOR')
        n={'user_id':'UREVIEWER','task_id':None,'kind':'review'};self.assertIsNone(render(self.db,n));self.call('add',['UREVIEWER']);out=render(self.db,n)[0];self.assertIn('<@UREVIEWER>',out);self.assertNotIn('<@UEDITOR>',out)
    def test_injected_mentions(self):
        self.call('add',['UEDITOR']);self.call('assign',['UEDITOR','<!channel>','<@UOTHER> @everyone','P1','none']);out=render(self.db,self.db.pending()[0])[0];self.assertNotIn('<!channel>',out);self.assertNotIn('<@UOTHER>',out);self.assertNotIn('@everyone',out)
    def test_reassign_suppresses_stale_notice(self):
        self.call('add',['UEDITOR']);self.assign();self.call('reassign',['CV-1','UOTHER','Switch editor']);self.assertIsNone(render(self.db,self.db.pending()[0]))
    def test_uncertain_delivery_not_repeated(self):
        self.db.enqueue('x','morning','UEDITOR');self.db.state('x','sending');self.db.recover();self.assertFalse(self.db.pending());self.assertEqual(self.db.failures()[0]['state'],'uncertain')
    def test_slack_escaped_url(self):
        self.assign();self.call('submit',['CV-1','<https://example.com/render|Render>'],'UEDITOR');self.assertEqual(self.db.get(1)['render'],'https://example.com/render')
    def test_deadline_ist(self):
        self.assign();self.assertEqual(self.db.get(1)['due'],'2026-12-10T12:30:00+00:00')
if __name__=='__main__':unittest.main(verbosity=2)
