import unittest, os
from datetime import datetime
from unittest.mock import patch
from tracker import IST, Tracker
from delivery import short_title, short_due, task_update, person
import operations as ops
from auto_tasks import Intake

class Formatting(unittest.TestCase):
    def setUp(self):
        self.title='Edit “TBSB0065 - EPIC GAMES”. Top priority (P0). Complete this by 7 PM today (EOD)'
        self.t={'id':2,'title':self.title,'project':'Production','owner':'U07N2P2D465','priority':'P0','status':'In Progress','due':'2026-12-09T13:30:00+00:00','progress_text':'40% — ETA 6 PM','note':'Private note','version':1}
        self.dt=datetime(2026,12,9,15,32,tzinfo=IST)
    def test_screenshot_title(self):self.assertEqual(short_title(self.t),'TBSB0065 - EPIC GAMES');self.assertEqual(self.t['title'],self.title)
    def test_exact_progress(self):
        self.assertEqual(task_update(self.t,'progress',self.dt,True),'📊 *TBSB0065 - EPIC GAMES* · CV-2\nSuraj · Progress: 40% — ETA 6 PM')
    def test_deadline(self):self.assertEqual(short_due(self.t,self.dt),'Today, 7 PM IST');self.assertIn('Due Today, 7 PM IST',task_update(self.t,'assign',self.dt,True))
    def test_other_title_unchanged(self):self.assertEqual(short_title({'title':'Create a better title. Due diligence guide'}),'Create a better title. Due diligence guide')
    def test_notes_not_exposed_in_work_channel(self):self.assertNotIn('Private note',task_update(self.t,'pause'));self.assertIn('Private note',task_update(self.t,'pause',owner=True,include_note=True))
    def test_names_no_pings(self):
        with patch.dict(os.environ,{'SLACK_DISPLAY_NAMES':'UOTHER:<@UADMIN>'}):self.assertNotIn('<@',person('UOTHER'))
        self.assertEqual(person('U0A1G7MQ8HG'),'Rahul')
    def test_revision_detail_and_version(self):self.assertIn('V1',task_update(self.t,'submit'));self.assertIn('Revisions Required',task_update(self.t,'revise'))
    def test_real_delivery(self):
        db=Tracker(':memory:');admin='UADMIN';manager={admin};central='CREMIND';ch='CWORK';u=self.t['owner']
        try:
            intake=Intake(db,admin,manager,central);ops.init(db,central,manager);intake.enable(ch,u,'Production','live',admin)
            db.command('assign',admin,'assign',[u,'Production',self.title,'P0','2026-12-09 19:00'],True,True,ch)
            db.command('progress',u,'progress',['CV-1','40% — ETA 6 PM'],False,False,ch)
            notices=[n for n in db.pending() if n['kind']=='manager_event'];dest,msgs=ops.delivery(db,notices[-1],central,manager,self.dt)
            self.assertEqual(dest,central);self.assertEqual(msgs[0],'📊 *TBSB0065 - EPIC GAMES* · CV-1\nSuraj · Progress: 40% — ETA 6 PM');self.assertEqual(db.get(1)['title'],self.title)
        finally:db.db.close()
