import unittest
from datetime import datetime
from tracker import Tracker, IST
import checkin as ci

class Checkins(unittest.TestCase):
    def setUp(self):
        self.db=Tracker(':memory:'); self.dt=datetime(2026,12,9,10,0,tzinfo=IST)
        self.event={'user':'UEDITOR','channel':'CWORK','text':'Good morning!'}
        self.watch={'CWORK'}
    def add(self): self.db.command('add','UADMIN','add',['UEDITOR'],True,True)
    def task(self): self.db.command('assign','UADMIN','assign',['UEDITOR','Internal','Test','P1','none'],True,True)
    def run_event(self): return ci.process(self.db,self.event,self.watch,self.dt)
    def test_allowed_once(self):
        self.add();self.task();self.assertEqual(self.run_event(),'check-in queued');self.assertIn('already recorded',self.run_event())
    def test_unlisted(self):
        self.task();self.assertIn('not on reminder allowlist',self.run_event());self.assertIsNone(ci.status(self.db,'UEDITOR',self.dt))
    def test_wrong_channel(self):
        self.add();self.task();self.watch=set();self.assertIn('not in WATCH',self.run_event())
    def test_no_tasks_then_assignment(self):
        self.add();self.assertIn('no pending tasks',self.run_event());self.assertIsNone(ci.status(self.db,'UEDITOR',self.dt));self.task();self.assertEqual(self.run_event(),'check-in queued')
    def test_skipped_retry(self):
        self.add();self.task();self.run_event();self.db.state(ci.key_for('UEDITOR',self.dt),'skipped');self.assertEqual(self.run_event(),'check-in queued')
    def test_failed_explicit_reset(self):
        self.add();self.task();self.run_event();self.db.state(ci.key_for('UEDITOR',self.dt),'failed','channel_not_found');self.assertIn('channel_not_found',self.run_event());self.assertIn('reset',ci.reset(self.db,'UEDITOR',self.dt));self.assertEqual(self.run_event(),'check-in queued');self.assertEqual(len(self.db.failures()),1)
    def test_reset_pending(self):
        self.add();self.task();self.run_event();self.assertIn('still queued',ci.reset(self.db,'UEDITOR',self.dt))
    def test_bot_and_non_greeting(self):
        self.add();self.task();self.event['bot_id']='B123';self.assertIn('ignored',self.run_event());del self.event['bot_id'];self.event['text']='Hello';self.assertIn('not a morning greeting',self.run_event())
    def test_sunday(self):
        self.add();self.task();self.dt=datetime(2026,12,13,10,0,tzinfo=IST);self.assertIn('Sunday',self.run_event())
    def test_new_phrases(self):
        for phrase in ['Morning', 'morning!', 'Morning team', 'Signing in', 'Singing in', 'Sign in', 'Sign-in', 'Signed in', 'Signin', 'Logging in', 'Logged in', 'Checking in', 'Check-in', 'Present', 'Online', 'Morning, signing in', 'Morning signing in', 'Morning ☀️', 'GM team', 'Good-morning']:
            with self.subTest(phrase=phrase): self.assertTrue(ci.is_checkin(phrase))
    def test_unrelated_messages(self):
        for phrase in ['Morning meeting at 10', 'I will sign in later', 'Sign in to the portal', 'Online resources', 'Present the video', 'Good afternoon', 'Good night', 'Signing out', 'Logged out']:
            with self.subTest(phrase=phrase): self.assertFalse(ci.is_checkin(phrase))
    def test_aliases_share_daily_key(self):
        self.add();self.task();self.event['text']='Morning';self.assertEqual(self.run_event(),'check-in queued');self.event['text']='Signing in';self.assertIn('already recorded',self.run_event())
    def test_alias_unlisted(self):
        self.task();self.event['text']='Singing in';self.assertIn('not on reminder allowlist',self.run_event())
if __name__=='__main__': unittest.main()
