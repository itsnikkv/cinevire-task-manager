import unittest
from datetime import datetime,timedelta
from unittest.mock import patch
from tracker import Tracker,IST
from auto_tasks import Intake
import worklog as w
import operations as ops
from panels import dashboard

class WorklogSync(unittest.TestCase):
    def setUp(self):
        self.dt=datetime(2026,12,9,11,0,tzinfo=IST);self.admin='UADMIN';self.actor='U07N2P2D465';self.ch='CSTATUS';self.home='CWORK';self.central='CREMIND';self.i=0
        self.clock=patch('tracker.now',side_effect=lambda:self.dt);self.clock.start();self.addCleanup(self.clock.stop)
        self.wclock=patch('worklog.now',side_effect=lambda:self.dt);self.wclock.start();self.addCleanup(self.wclock.stop)
        self.db=Tracker(':memory:');self.addCleanup(self.db.db.close);self.intake=Intake(self.db,self.admin,{self.admin},self.central);ops.init(self.db,self.central,{self.admin});self.intake.enable(self.home,self.actor,'Production','live',self.admin);w.init(self.db,True);self.db.worklog_active_channel=lambda:self.ch
        self.assign();self.dt+=timedelta(minutes=1)
    def call(self,verb,args,actor=None):
        self.i+=1;actor=actor or self.admin;return self.db.command('cmd'+str(self.i),actor,verb,args,actor==self.admin,actor==self.admin,self.central)
    def assign(self,title='Edit “TBSB0065 - EPIC GAMES”. Top priority (P0). Complete this by 7 PM today (EOD)',p='P0',owner=None):
        return self.call('assign',[owner or self.actor,'Production',title,p,'none'])
    def send(self,text='Entering V1_TBSB0065 - EPIC GAMES_SJ',minutes=0,**kw):
        self.dt+=timedelta(minutes=minutes);return w.receive(self.db,self.ch,{'channel':self.ch,'user':self.actor,'ts':str(self.dt.timestamp()),'text':text,**kw})
    def exit(self,minutes=10):return self.send('Exiting V1_TBSB0065 - EPIC GAMES_SJ',minutes)
    def status(self):return self.db.get(1)['status']
    def alerts(self):return '\n'.join(w.deliver(self.db,n,self.central)[1][0] for n in self.db.pending() if n['kind']=='worklog_event')
    def notices(self,kind):return [n for n in self.db.pending() if n['kind']==kind]
    def test_enter_exit_resume_and_time(self):
        self.send();self.assertEqual(self.status(),'In Progress');self.exit();self.assertEqual(self.status(),'Paused');self.send(minutes=5);self.assertEqual(self.status(),'In Progress');self.exit(20);self.assertEqual(w.task_metrics(self.db,self.db.get(1))['closed'],30*60000000)
    def test_preserves_progress_eta_and_note(self):
        self.call('progress',['CV-1','40% — ETA 6 PM'],self.actor);self.send(minutes=1);self.exit();self.assertEqual(self.db.get(1)['progress_text'],'40% — ETA 6 PM');self.assertIn('worklog_pause',[x['action'] for x in self.db.history(1,self.admin,True)])
    def test_submission_and_approval_preserved(self):
        self.send();self.call('submit',['CV-1','https://example.com/render'],self.actor);self.exit();self.assertEqual(self.status(),'Ready for Review');self.call('approve',['CV-1']);self.send(minutes=1);self.assertEqual(self.status(),'Approved')
    def test_block_preserved(self):
        self.call('block',['CV-1','Missing assets'],self.actor);self.send();self.assertEqual(self.status(),'Blocked');self.assertIn('Blocked preserved',self.alerts())
    def test_duplicate_and_unmatched_exit(self):
        self.send('Exiting V1_TBSB0065 - EPIC GAMES_SJ');self.assertEqual(self.status(),'Assigned');self.send(minutes=1);r=self.db.revision(1);self.send(minutes=1);self.assertEqual(self.db.revision(1),r)
    def test_multiple_tasks_switch_and_priority(self):
        self.assign('TBL0031 - MX Master','P2');self.send();self.send('Exiting V1_TBSB0065 - EPIC GAMES_SJ\nEntering V2_TBL0031 - MX Master_SJ',10);self.assertEqual(self.status(),'Paused');self.assertEqual(self.db.get(2)['status'],'In Progress');self.assertIn('Urgent pending',self.alerts())
    def test_unassigned_and_ambiguous(self):
        self.send('Entering V1_TBSB0999 - Unassigned_SJ');self.assertIn('No matching assignment',self.alerts());self.assertIn('Urgent pending',self.alerts());self.assign('TBSB0065 - duplicate');self.send(minutes=1);self.assertEqual(self.status(),'Assigned');self.assertIn('Ambiguous assignment',self.alerts())
    def test_other_editor_cannot_start(self):
        self.send(user='URAHUL');self.assertEqual(self.status(),'Assigned');self.assertIn('No matching assignment',self.alerts())
    def test_history_import_does_not_mutate(self):
        event={'channel':self.ch,'user':self.actor,'ts':str(self.dt.timestamp()),'text':'Entering V1_TBSB0065 - EPIC GAMES_SJ'};w.receive(self.db,self.ch,event,quiet=True);self.assertEqual(self.status(),'Assigned');self.assertFalse(self.notices('worklog_event'));self.assertIn('Open since',w.task_time_line(self.db,self.db.get(1)))
    def test_late_entry_does_not_mutate(self):
        ts=self.dt.timestamp();self.dt+=timedelta(minutes=20);w.receive(self.db,self.ch,{'channel':self.ch,'user':self.actor,'ts':str(ts),'text':'Entering V1_TBSB0065 - EPIC GAMES_SJ'});self.assertEqual(self.status(),'Assigned');self.assertIn('History recalculated only',self.alerts())
    def test_edit_recalculates_time_without_state_rewind(self):
        self.send();self.exit();self.dt+=timedelta(minutes=1);ts=(self.dt-timedelta(minutes=1)).timestamp();w.receive(self.db,self.ch,{'channel':self.ch,'subtype':'message_deleted','deleted_ts':str(ts),'event_ts':str(self.dt.timestamp())});self.assertEqual(self.status(),'Paused');self.assertEqual(w.task_metrics(self.db,self.db.get(1))['closed'],0);self.assertIn('History recalculated only',self.alerts())
    def test_followups_reset_and_stop(self):
        self.call('add',[self.actor]);self.dt+=timedelta(minutes=31);ops.tick(self.db,self.central,{self.admin},self.dt);self.assertEqual(len(self.notices('followup')),1);self.send();self.assertFalse(self.notices('followup'));self.dt+=timedelta(minutes=29);ops.tick(self.db,self.central,{self.admin},self.dt);self.assertFalse(self.notices('followup'));self.dt+=timedelta(minutes=1);ops.tick(self.db,self.central,{self.admin},self.dt);self.assertEqual(len(self.notices('followup')),1);self.exit();self.assertFalse(self.notices('followup'));self.dt+=timedelta(minutes=60);ops.tick(self.db,self.central,{self.admin},self.dt);self.assertFalse(self.notices('followup'))
    def test_channel_sync_no_ping_without_allowlist(self):
        self.send();n=[n for n in self.notices('channel_sync') if n['key'].startswith('worklog-sync:')][0];ch,msg=ops.delivery(self.db,n,self.central,{self.admin},self.dt);self.assertEqual(ch,self.home);self.assertNotIn('<@',msg[0]);self.assertFalse(self.db.allowed());self.assertNotIn('<@',self.alerts())
    def test_dashboard_and_report(self):
        self.send();self.exit();text=str(dashboard(self.db,self.admin,True,True,self.central,all_tasks=True));self.assertIn('Logged 0h 10m',text);self.assertIn('Logged 0h 10m','\n'.join(ops.report(self.db,'daily',self.dt)))
    def test_reassignment_no_wrong_pause(self):
        self.send();self.call('reassign',['CV-1','URAHUL','Workload']);self.exit();self.assertEqual(self.status(),'Assigned');self.assertEqual(self.db.get(1)['owner'],'URAHUL');self.assertIn('Task reassigned',self.alerts());self.assertEqual(w.task_metrics(self.db,self.db.get(1))['closed'],10*60000000)
    def test_session_before_task_not_attributed(self):
        self.send('Entering V1_TBL0031 - MX Master_SJ');self.dt+=timedelta(minutes=1);self.assign('TBL0031 - MX Master','P2');self.send('Exiting V1_TBL0031 - MX Master_SJ',10);self.assertEqual(self.db.get(2)['status'],'Assigned');self.assertIsNone(w.task_metrics(self.db,self.db.get(2)))
    def test_overlap_not_double_counted(self):
        self.send();self.send('Entering V2_TBSB0065 - EPIC GAMES_SJ',10);self.exit(10);self.assertEqual(self.status(),'In Progress');self.send('Exiting V2_TBSB0065 - EPIC GAMES_SJ',10);self.assertEqual(self.status(),'Paused');self.assertEqual(w.task_metrics(self.db,self.db.get(1))['closed'],30*60000000)
    def test_later_manager_decision_preserved(self):
        self.send();ts=(self.dt+timedelta(minutes=1)).timestamp();self.dt+=timedelta(minutes=2);self.call('pause',['CV-1','Manager override']);self.call('start',['CV-1']);self.dt+=timedelta(minutes=1);w.receive(self.db,self.ch,{'channel':self.ch,'user':self.actor,'ts':str(ts),'text':'Exiting V1_TBSB0065 - EPIC GAMES_SJ'});self.assertEqual(self.status(),'In Progress');self.assertIn('Newer task decision',self.alerts())
    def test_route_change_prevents_old_session_update(self):
        self.send();n=[n for n in self.notices('channel_sync') if n['key'].startswith('worklog-sync:')][0];ops.set_route(self.db,self.actor,'-',self.central,self.admin,self.admin);self.assertIsNone(ops.delivery(self.db,n,self.central,{self.admin},self.dt))
    def test_progress_after_exit_keeps_paused(self):
        self.send();self.exit();self.call('progress',['CV-1','60% — ETA 6 PM'],self.actor);self.assertEqual(self.status(),'Paused');self.assertEqual(self.db.get(1)['progress_text'],'60% — ETA 6 PM')
