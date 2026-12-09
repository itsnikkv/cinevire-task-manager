import unittest,time,tempfile,os
from datetime import datetime,timedelta,timezone
from tracker import Tracker,IST,stamp
from auto_tasks import Intake,due,priority
import operations as ops

class V4(unittest.TestCase):
    def setUp(self):
        self.db=Tracker(':memory:');self.managers={'UADMIN'};self.central='CREMIND';self.auto=Intake(self.db,'UADMIN',self.managers,self.central);ops.init(self.db);self.auto.enable('CSURAJ','USURAJ','Production','live','UADMIN');self.i=0
        self.dt=datetime(2026,12,9,11,0,tzinfo=IST).astimezone(timezone.utc)
    def tearDown(self):self.db.db.close()
    def call(self,verb,args,actor='UADMIN',channel='CSURAJ'):
        self.i+=1;return self.db.command('test'+str(self.i),actor,verb,args,actor in self.managers,actor=='UADMIN',channel)
    def enroll(self):self.call('add',['USURAJ'])
    def assign(self,p='P0'):
        self.call('assign',['USURAJ','Production','TBSB0065 - EPIC GAMES',p,'none']);self.db.db.execute('UPDATE tasks SET updated_at=?,created_at=?',(stamp(self.dt-timedelta(minutes=45)),stamp(self.dt-timedelta(minutes=45))));self.db.db.commit()
    def deliver(self,n,dt=None):return ops.delivery(self.db,n,self.central,self.managers,dt or self.dt)
    def tick(self,dt=None):ops.tick(self.db,self.central,self.managers,dt or self.dt)
    def notice(self,kind):return [n for n in self.db.pending() if n['kind']==kind]
    def event(self,text,actor='UADMIN'):
        self.i+=1;self.auto.receive({'channel':'CSURAJ','user':actor,'ts':str(time.time()+self.i),'text':text});self.auto.process()
    def test_employee_channel_only(self):
        self.enroll();self.assign();self.db.enqueue('manual','checkin','USURAJ');dest,msgs=self.deliver(self.notice('checkin')[0]);self.assertEqual(dest,'CSURAJ');self.assertIn('<@USURAJ>',msgs[0]);self.assertNotIn('CREMIND',msgs[0])
    def test_unenrolled_no_ping(self):
        self.assign();self.assertIsNone(self.deliver(self.notice('assignment')[0]));dest,msgs=self.deliver(self.notice('channel_sync')[0]);self.assertEqual(dest,'CSURAJ');self.assertNotIn('<@USURAJ>',msgs[0]);self.tick();self.assertFalse(self.notice('followup'))
    def test_management_event_no_ping(self):
        self.assign();dest,msgs=self.deliver(self.notice('manager_event')[0]);self.assertEqual(dest,self.central);self.assertIn('TBSB0065',msgs[0]);self.assertNotIn('<@',msgs[0])
    def test_management_events_snapshot(self):
        self.assign();self.call('start',['CV-1'],'USURAJ');msgs=self.deliver(self.notice('manager_event')[0])[1];self.assertIn('Assigned',msgs[0]);self.assertNotIn('In Progress',msgs[0])
    def test_remove_after_queue(self):
        self.enroll();self.assign();self.tick();n=self.notice('followup')[0];self.call('remove',['USURAJ']);self.assertIsNone(self.deliver(n));self.assertFalse(self.notice('followup'))
    def test_ambiguous_route_fails_closed(self):
        self.enroll();self.assign();self.auto.enable('COTHER','USURAJ','Other','live','UADMIN');self.assertIsNone(ops.route(self.db,'USURAJ',self.central,self.managers));ops.set_route(self.db,'USURAJ','CSURAJ',self.central,'UADMIN','UADMIN');self.assertEqual(ops.route(self.db,'USURAJ',self.central,self.managers),'CSURAJ')
    def test_no_route_manager_fallback(self):
        self.enroll();self.assign();ops.set_route(self.db,'USURAJ','-',self.central,'UADMIN','UADMIN');self.db.enqueue('check','checkin','USURAJ');self.assertIsNone(self.deliver(self.notice('checkin')[0]));self.tick();self.assertFalse(self.notice('followup'))
    def test_route_requires_admin_and_sync(self):
        for channel,actor in [('CSURAJ','USURAJ'),('CREMIND','UADMIN'),('CUNKNOWN','UADMIN')]:
            with self.assertRaises(ValueError):ops.set_route(self.db,'USURAJ',channel,self.central,actor,'UADMIN')
    def test_sync_off_invalidates_route(self):
        self.enroll();self.assign();self.db.sync_toggle('CSURAJ',False,'UADMIN',True);self.assertIsNone(ops.route(self.db,'USURAJ',self.central,self.managers))
    def test_priority_followup_and_dedup(self):
        self.enroll();self.assign();self.tick();self.tick();self.assertEqual(len(self.notice('followup')),1);dest,msgs=self.deliver(self.notice('followup')[0]);self.assertEqual(dest,'CSURAJ');self.assertIn('progress 50%',msgs[0])
    def test_escalate_once(self):
        self.enroll();self.assign();self.tick();self.db.state(self.notice('followup')[0]['key'],'sent');dt2=self.dt+timedelta(minutes=30);self.tick(dt2);self.db.state(self.notice('followup')[0]['key'],'sent');dt3=dt2+timedelta(minutes=30);self.tick(dt3);self.tick(dt3);n=self.notice('escalation');self.assertEqual(len(n),1);dest,msgs=self.deliver(n[0],dt3);self.assertEqual(dest,self.central);self.assertNotIn('<@USURAJ>',msgs[0]);self.db.state(n[0]['key'],'sent');self.tick(dt3+timedelta(minutes=60));self.assertFalse(self.notice('followup'));self.assertFalse(self.notice('escalation'))
    def test_progress_invalidates_pending(self):
        self.enroll();self.assign();self.tick();n=self.notice('followup')[0];self.call('progress',['CV-1','50% — ETA 5 PM'],'USURAJ');self.assertIsNone(self.deliver(n));self.assertEqual(self.db.get(1)['progress_text'],'50% — ETA 5 PM');self.assertEqual(self.db.get(1)['status'],'In Progress')
    def test_submission_stops_followups(self):
        self.enroll();self.assign();self.tick();n=self.notice('followup')[0];self.call('submit',['CV-1','https://example.com/render'],'USURAJ');self.assertIsNone(self.deliver(n));self.db.state(n['key'],'skipped');self.tick(self.dt+timedelta(hours=2));self.assertFalse(self.notice('followup'))
    def test_custom_override_and_off(self):
        self.enroll();self.assign('P3');ops.configure(self.db,'CV-1','15','UADMIN',self.managers);self.db.db.execute('UPDATE followup_settings SET changed_at=?',(stamp(self.dt-timedelta(minutes=30)),));self.db.db.commit();self.tick();n=self.notice('followup')[0];ops.configure(self.db,'CV-1','off','UADMIN',self.managers);self.assertIsNone(self.deliver(n));self.assertFalse(self.notice('followup'))
    def test_invalid_progress_and_followup(self):
        self.assign();
        with self.assertRaises(ValueError):self.call('progress',['CV-1','105%'],'USURAJ')
        with self.assertRaises(ValueError):self.call('followup',['CV-1','30'],'USURAJ')
        with self.assertRaises(ValueError):self.call('followup',['CV-1','3'])
    def test_no_sunday_or_after_hours(self):
        self.enroll();self.assign();self.tick(datetime(2026,12,13,12,0,tzinfo=IST));self.tick(datetime(2026,12,9,20,0,tzinfo=IST));self.assertFalse(self.notice('followup'))
    def test_natural_assignment_code_and_eod(self):
        self.event('TBSB0065 - EPIC GAMES');self.assertEqual(len(self.db.rows()),1);self.event('TBSB0065 top priority, due EOD');t=self.db.get(1);self.assertEqual(t['priority'],'P0');self.assertTrue(t['due'].endswith('13:30:00+00:00'));self.assertEqual(len(self.db.rows()),1)
    def test_natural_progress_and_followup(self):
        self.event('Edit TBSB0065 - EPIC GAMES');self.event('TBSB0065 progress 45% ETA 5 PM','USURAJ');self.assertIn('45%',self.db.get(1)['progress_text']);self.event('Get an update on TBSB0065 every 30 minutes until submitted');self.assertEqual(ops.interval(self.db,self.db.get(1))[0],30)
    def test_no_unlinked_reference_guess(self):
        self.event('Edit TBSB0065 - EPIC GAMES');self.event('This video is top priority due EOD');self.assertEqual(self.db.get(1)['priority'],'P2')
    def test_unlinked_home_progress_explicit(self):
        self.call('assign',['USURAJ','Production','Old task','P2','none'],channel='COTHER');self.event('CV-1 progress 40%','USURAJ');self.assertEqual(self.db.get(1)['progress_text'],'40%')
    def test_reports_untagged(self):
        self.assign();self.tick(datetime(2026,12,9,12,0,tzinfo=IST));m=self.notice('management_midday')[0];dest,msgs=self.deliver(m);self.assertEqual(dest,self.central);self.assertNotIn('<@',msgs[0]);self.assertIn('Open 1',msgs[0])
    def test_work_channel_metadata_only(self):
        self.enroll();self.assign();self.call('submit',['CV-1','https://secret.example/render'],'USURAJ');self.db.enqueue('manual','checkin','USURAJ');out=self.deliver(self.notice('checkin')[0])[1];self.assertNotIn('secret.example',str(out))
    def test_failed_followup_no_blind_repeat(self):
        self.enroll();self.assign();self.tick();self.db.state(self.notice('followup')[0]['key'],'uncertain');self.tick(self.dt+timedelta(hours=2));self.assertFalse(self.notice('followup'))
    def test_manager_personal_reminder_stays_central(self):
        self.call('add',['UADMIN']);self.call('assign',['UADMIN','Internal','Manager task','P2','none']);self.db.enqueue('admin-check','checkin','UADMIN');self.assertEqual(self.deliver(self.notice('checkin')[0])[0],self.central)

if __name__=='__main__':unittest.main()
