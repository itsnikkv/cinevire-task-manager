import unittest
from tracker import Tracker
from auto_tasks import Intake
import operations as ops

class CentralRouting(unittest.TestCase):
    def setUp(self):
        self.db=Tracker(':memory:'); self.managers={'UADMIN'};self.central='CREMIND';self.intake=Intake(self.db,'UADMIN',self.managers,self.central);ops.init(self.db,self.central,self.managers)
        self.db.sync_toggle('CRAHUL',True,'UADMIN',True)
    def tearDown(self):self.db.db.close()
    def assign(self):return self.db.command('new','UADMIN','assign',['URAHUL','Techy Bears','TBSP0050 - JIO VS AIRTEL','P3','none'],True,True,self.central)
    def route(self):ops.set_route(self.db,'URAHUL','CRAHUL',self.central,'UADMIN','UADMIN')
    def notices(self,kind):return [n for n in self.db.pending() if n['kind']==kind]
    def deliver(self,n):return ops.delivery(self.db,n,self.central,self.managers)
    def test_central_assignment_unenrolled(self):
        self.route();self.assign();out=self.deliver(self.notices('channel_sync')[0]);self.assertEqual(out[0],'CRAHUL');self.assertIn('New assignment',out[1][0]);self.assertNotIn('<@',out[1][0]);self.assertIsNone(self.deliver(self.notices('assignment')[0]));self.assertEqual(self.deliver(self.notices('manager_event')[0])[0],self.central)
    def test_allowlisted_no_duplicate(self):
        self.route();self.db.command('add','UADMIN','add',['URAHUL'],True,True);self.assign();self.assertIsNone(self.deliver(self.notices('assignment')[0]));self.assertIn('<@URAHUL>',self.deliver(self.notices('channel_sync')[0])[1][0])
    def test_existing_publish(self):
        self.assertIn('No authorized editor channel',self.assign());self.route();self.assertIn('queued',ops.publish(self.db,'CV-1',self.central,self.managers,'UADMIN'));self.assertEqual(len(self.db.rows()),1);self.assertEqual(self.deliver(self.notices('channel_sync')[0])[0],'CRAHUL');self.assertIn('already',ops.publish(self.db,'CV-1',self.central,self.managers,'UADMIN'));self.assertEqual(len(self.notices('channel_sync')),1)
    def test_missing_route(self):
        self.assign();self.assertFalse(self.notices('channel_sync'));self.assertRaises(ValueError,ops.publish,self.db,'CV-1',self.central,self.managers,'UADMIN')
    def test_route_from_auto_config(self):
        self.intake.enable('CRAHUL','URAHUL','Production','live','UADMIN');self.assign();self.assertEqual(self.deliver(self.notices('channel_sync')[0])[0],'CRAHUL')
    def test_future_status_sync(self):
        self.route();self.assign();self.db.command('start','URAHUL','start',['CV-1'],False,False,'CRAHUL');self.assertEqual([self.deliver(n)[0] for n in self.notices('channel_sync')],['CRAHUL','CRAHUL'])
    def test_publish_manager_only(self):
        self.assign();self.route();self.assertRaises(ValueError,ops.publish,self.db,'CV-1',self.central,self.managers,'URAHUL')
    def test_publish_no_replay_uncertain(self):
        self.assign();self.route();self.db.state(self.notices('assignment')[0]['key'],'uncertain');self.assertRaises(ValueError,ops.publish,self.db,'CV-1',self.central,self.managers,'UADMIN')
    def test_sync_disabled(self):
        self.route();self.assign();n=self.notices('channel_sync')[0];self.db.sync_toggle('CRAHUL',False,'UADMIN',True);self.assertIsNone(self.deliver(n))
