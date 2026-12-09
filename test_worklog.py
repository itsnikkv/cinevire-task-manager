import unittest
from datetime import datetime,timedelta
from tracker import Tracker,IST
import worklog as w
class WorklogTests(unittest.TestCase):
    def setUp(self):
        self.db=Tracker(':memory:');w.init(self.db);self.ch='CSTATUS';self.t=datetime(2026,12,9,14,20,tzinfo=IST);self.base=self.t.timestamp()
    def tearDown(self):self.db.db.close()
    def event(self,text,mins=0,user='USURAJ',**kw):
        return {'channel':self.ch,'user':user,'ts':str(self.base+mins*60),'text':text,**kw}
    def send(self,*a,**kw):return w.receive(self.db,self.ch,self.event(*a,**kw))
    def ss(self):return w.sessions(self.db,self.ch)
    def notices(self):return [n for n in self.db.pending() if n['kind']=='worklog_event']
    def test_enter_exit(self):
        self.send('🟢 Entering V2_TBL0031 - MX Master 3S vs 1st Copies_SJ');self.send('🔴 Exiting V2_TBL0031 - MX Master 3S vs 1st Copies_SJ',29);s,e=self.ss();self.assertEqual(w.duration(s[0]['end']-s[0]['start']),'0h 29m');self.assertEqual(len(self.notices()),2)
    def test_multi(self):
        self.send('🟢 Entering V2_TBL0031 - MX Master 3S vs 1st Copies_SJ');self.send('🔴 Exiting V2_TBL0031 - MX Master 3S vs 1st Copies_SJ\n🟢 Entering V1_TBSB0065 - EPIC GAMES_SJ',29);s,e=self.ss();self.assertEqual(len(s),2);self.assertEqual(s[0]['end'],s[1]['start']);self.assertIsNone(s[1]['end'])
    def test_slack_emoji(self):self.assertEqual(len(w.parse(':large_green_circle: Entering v7_Investor DNA_SJ\n:red_circle: Exiting V7_Investor DNA_SJ')),2)
    def test_duplicates(self):
        self.assertTrue(self.send('Entering V1_Test_SJ'));self.assertFalse(self.send('Entering V1_Test_SJ'));self.send('Entering V1_Test_SJ',5);s,e=self.ss();self.assertEqual(len(s),1);self.assertIn('duplicate',e[-1]['flag'])
    def test_case_and_version(self):
        self.send('Entering v1_Test_SJ');self.send('Exiting V2_Test_SJ',5);self.send('Exiting V1_Test_SJ',10);s,e=self.ss();self.assertEqual(w.duration(s[0]['end']-s[0]['start']),'0h 10m');self.assertIn('no matching',e[1]['flag'])
    def test_distinct_users(self):
        self.send('Entering V2_Test_SJ');self.send('Entering V2_Test_RD',1,user='URAHUL');self.send('Exiting V2_Test_RD',10,user='URAHUL');self.assertEqual(len(self.ss()[0]),2);self.assertIsNone(self.ss()[0][-1]['end'])
    def test_edit(self):
        self.send('Entering V1_Test_SJ');self.send('Exiting V1_Test_SJ',10);m=self.event('Entering V2_Test_SJ');m['edited']={'ts':str(self.base+700)};self.assertTrue(w.receive(self.db,self.ch,{'channel':self.ch,'subtype':'message_changed','message':m}));s,e=self.ss();self.assertIsNone(s[0]['end']);self.assertIn('no matching',e[1]['flag']);self.assertFalse(self.send('Entering V1_Test_SJ'))
    def test_delete(self):
        self.send('Entering V1_Test_SJ');self.send('Exiting V1_Test_SJ',10);w.receive(self.db,self.ch,{'channel':self.ch,'subtype':'message_deleted','deleted_ts':str(self.base+600),'event_ts':str(self.base+700)});self.assertIsNone(self.ss()[0][0]['end'])
    def test_overlap(self):
        self.send('Entering V1_A_SJ');self.send('Entering V1_B_SJ',10);self.send('Exiting V1_A_SJ',20);self.send('Exiting V1_B_SJ',30);self.assertIn('overlapping',self.ss()[1][1]['flag']);report='\n'.join(w.report(self.db,self.ch,'today',self.t+timedelta(minutes=40)));self.assertIn('Closed recorded time: 0h 30m',report)
    def test_cross_midnight(self):
        self.send('Entering V1_Test_SJ');self.send('Exiting V1_Test_SJ',12*60);r='\n'.join(w.report(self.db,self.ch,'today',self.t+timedelta(hours=13)));self.assertIn('Closed recorded time: 2h 20m',r)
    def test_stale(self):
        self.send('Entering V1_Test_SJ');w.stale(self.db,self.ch,self.t+timedelta(hours=13));w.stale(self.db,self.ch,self.t+timedelta(hours=14));self.assertEqual(len(self.notices()),2)
    def test_quiet_import(self):
        w.receive(self.db,self.ch,self.event('Entering V1_Test_SJ'),quiet=True);self.assertFalse(self.notices());self.assertEqual(len(self.ss()[0]),1)
    def test_nonwork_ignored(self):
        self.assertFalse(self.send('Good morning'));self.assertFalse(self.send('Entering V1_Test_SJ',bot_id='B1'));self.assertFalse(self.send('Entering V1_Test_SJ',channel='COTHER'));self.assertFalse(self.send('Entering V1_Test_SJ',thread_ts='1'));self.assertFalse(self.notices())
    def test_task_match_and_no_mutation(self):
        self.db.command('a','UADMIN','assign',['USURAJ','Production','TBSB0065 - EPIC GAMES','P0','none'],True,True);self.send('Entering V1_TBSB0065 - EPIC GAMES_SJ');self.assertEqual(w.match_task(self.db,'USURAJ','V1_TBSB0065 - EPIC GAMES_SJ'),'CV-1');self.assertEqual(self.db.get(1)['status'],'Assigned');self.assertEqual(w.match_task(self.db,'URAHUL','V1_TBSB0065 - EPIC GAMES_RD'),'unlinked')
    def test_manager_delivery_no_ping(self):
        self.send('Entering V1_<@UADMIN>_SJ');dest,msgs=w.deliver(self.db,self.notices()[0],'CMANAGERS');self.assertEqual(dest,'CMANAGERS');self.assertNotIn('<@',msgs[0]);self.assertFalse(self.db.allowed())
    def test_out_of_order(self):
        self.send('Exiting V1_Test_SJ',10);self.send('Entering V1_Test_SJ');self.assertEqual(w.duration(self.ss()[0][0]['end']-self.ss()[0][0]['start']),'0h 10m')
    def test_config(self):
        self.assertEqual(w.get_channel(self.db,self.ch),self.ch);w.set_channel(self.db,'-');self.assertEqual(w.get_channel(self.db,self.ch),'-')
    def test_recovery_summary_and_no_replay(self):
        from unittest.mock import Mock
        client=Mock();client.conversations_history.return_value={'messages':[self.event('Entering V1_Test_SJ')],'has_more':False}
        self.assertEqual(w.recover_recent(self.db,self.ch,client),(1,True));self.assertEqual(len(self.notices()),1)
        self.assertEqual(w.recover_recent(self.db,self.ch,client),(0,True));self.assertEqual(len(self.notices()),1)
    def test_disabled_delivery(self):
        self.send('Entering V1_Test_SJ');self.assertIsNone(w.deliver(self.db,self.notices()[0],'CMANAGER','-'))
