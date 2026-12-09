import unittest
from tracker import Tracker
from panels import modal,read_form,dashboard
from auto_tasks import Intake
import operations as ops
class BulkTests(unittest.TestCase):
    def setUp(self):
        self.db=Tracker(':memory:'); self.managers={'UADMIN'}; self.central='CREMIND';self.intake=Intake(self.db,'UADMIN',self.managers,self.central);ops.init(self.db,self.central,self.managers)
        self.db.sync_toggle('CRAHUL',True,'UADMIN',True);ops.set_route(self.db,'URAHUL','CRAHUL',self.central,'UADMIN','UADMIN')
    def tearDown(self): self.db.db.close()
    def batch(self,titles='TBSP0051 - A\nTBSP0052 - B',key='batch',manager=True,priority='P1',due='none'):
        return self.db.command(key,'UADMIN' if manager else 'URAHUL','bulk',['URAHUL','Techy Bears',titles,priority,due],manager,manager,self.central)
    def test_independent_tasks_and_routes(self):
        self.assertIn('2 tasks assigned',self.batch());rows=self.db.rows(); self.assertEqual(len(rows),2);self.assertEqual({t['priority'] for t in rows},{'P1'});self.assertEqual({t['owner'] for t in rows},{'URAHUL'});self.assertEqual(self.db.allowed(),set());notices=[n for n in self.db.pending() if n['kind']=='channel_sync'];self.assertEqual(len(notices),2)
        for n in notices:
            ch,msg=ops.delivery(self.db,n,self.central,self.managers);self.assertEqual(ch,'CRAHUL');self.assertNotIn('<@',msg[0]);self.assertEqual(len(self.db.history(n['task_id'],'UADMIN',True)),1)
    def test_same_submission_replayed(self):
        self.assertEqual(self.batch(),self.batch());self.assertEqual(len(self.db.rows()),2)
    def test_existing_and_duplicate_atomic(self):
        self.batch();self.assertRaises(ValueError,self.batch,'New task\nTBSP0051 - changed title','second');self.assertEqual(len(self.db.rows()),2);self.assertRaises(ValueError,self.batch,'Another\n another ','third');self.assertEqual(len(self.db.rows()),2)
    def test_invalid_and_permission(self):
        self.assertRaises(ValueError,self.batch,manager=False);self.assertRaises(ValueError,self.batch,priority='P9');self.assertRaises(ValueError,self.batch,due='tomorrow');self.assertEqual(self.db.rows(),[])
    def test_missing_route(self):
        self.db.sync_toggle('CRAHUL',False,'UADMIN',True);self.assertRaises(ValueError,self.batch);self.assertEqual(self.db.rows(),[])
    def test_batch_limit(self):
        self.assertRaises(ValueError,self.batch,'\n'.join(str(x) for x in range(21)));self.assertEqual(self.db.rows(),[])
    def test_blank_lines_and_deadline(self):
        self.batch(' A\n\nB ',due='2026-12-10 18:00');self.assertEqual({t['title'] for t in self.db.rows()},{'A','B'});self.assertEqual({t['due'] for t in self.db.rows()},{'2026-12-10T12:30:00+00:00'})
    def test_form_and_dashboard(self):
        v=modal('bulk',self.central);v['state']={'values':{'owner':{'value':{'selected_user':'URAHUL'}},'project':{'value':{'value':'TB'}},'titles':{'value':{'value':'A\nB'}},'priority':{'value':{'selected_option':{'value':'P2'}}}}};self.assertEqual(read_form(v),('bulk',['URAHUL','TB','A\nB','P2','none'],self.central,None,'titles'));self.assertIn('Bulk assign',str(dashboard(self.db,'UADMIN',True,True,self.central)));self.assertNotIn('Bulk assign',str(dashboard(self.db,'URAHUL',False,False,self.central)))
