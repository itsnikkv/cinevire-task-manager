import unittest
from unittest.mock import Mock,patch
from datetime import timedelta
from tracker import Tracker,now
import shared as sh, operations as ops, worklog as wl

class SingleReviewTests(unittest.TestCase):
    def setUp(self):
        self.db=Tracker(':memory:');self.addCleanup(self.db.db.close)
        self.admin='UADMIN';self.a='USURAJ';self.b='URAHUL';self.ch='CREVIEW';self.central='CREMIND';self.i=0;self.dt=now().replace(microsecond=0)
        self.addCleanup(patch.stopall)
        for module in ['tracker','shared','worklog']:
            patch(module+'.now',side_effect=lambda:self.dt).start()
        ops.init(self.db,self.central,{self.admin});wl.init(self.db,True)
        for u,c in [(self.a,'CSURAJ'),(self.b,'CRAHUL')]:
            self.db.sync_toggle(c,True,self.admin,True);ops.set_route(self.db,u,c,self.central,self.admin,self.admin)
    def cmd(self,verb,args,actor=None):
        self.i+=1;actor=actor or self.admin
        return self.db.command('test:'+str(self.i),actor,verb,args,actor==self.admin,actor==self.admin,self.central)
    def assign(self,title='Edit “TBSB0065 - EPIC GAMES”. Top priority (P0). Complete this by 7 PM today (EOD)',owner=None):
        self.cmd('assign',[owner or self.a,'Production',title,'P0','none'])
    def event(self,text,actor=None,root=None):
        self.dt+=timedelta(seconds=10);e={'channel':self.ch,'user':actor or self.a,'text':text,'ts':f'{self.dt.timestamp():.6f}'}
        if root:e['thread_ts']=root
        return e
    def receive(self,e,client=None):return sh.receive(self.db,e,self.ch,{self.admin},client)
    def root(self,title='TBSB0065 - Epic Games - Thread :thread:'):
        e=self.event(title);self.receive(e);return e['ts']
    def reply(self,root,text='<https://f.io/render1|Epic Games V1>',actor=None):
        e=self.event(text,actor,root);self.receive(e);return e
    def test_existing_realistic_title(self):
        self.assign();root=self.root();self.reply(root)
        t=self.db.get(1);self.assertEqual(t['status'],'Ready for Review');self.assertEqual(t['render'],'https://f.io/render1');self.assertEqual(t['version'],1)
        m=[ops.delivery(self.db,n,self.central,{self.admin}) for n in self.db.pending() if n['kind']=='manager_event'];self.assertTrue(any('|Review>' in x[1][0] for x in m))
    def test_retry_and_same_link(self):
        self.assign();root=self.root();e=self.reply(root);self.receive(e);self.reply(root);self.assertEqual(self.db.get(1)['version'],1)
    def test_new_version_and_old_replay(self):
        self.assign();root=self.root();e=self.reply(root);self.cmd('revise',['CV-1','feedback']);self.reply(root,'https://f.io/render2');self.receive(e);self.assertEqual(self.db.get(1)['version'],2);self.assertEqual(self.db.get(1)['render'],'https://f.io/render2')
    def test_same_link_after_revision_not_new(self):
        self.assign();root=self.root();self.reply(root);self.cmd('revise',['CV-1','feedback']);self.reply(root);self.assertEqual(self.db.get(1)['status'],'Revisions Required')
    def test_wrong_editor_and_manager_feedback(self):
        self.assign();root=self.root();self.reply(root,actor=self.b);self.reply(root,actor=self.admin);self.assertEqual(self.db.get(1)['status'],'Assigned')
    def test_non_review_url_and_multiple_links(self):
        self.assign();root=self.root();self.reply(root,'https://example.com/reference');self.reply(root,'https://f.io/a https://f.io/b');self.assertEqual(self.db.get(1)['status'],'Assigned')
    def test_exact_name_without_code(self):
        self.assign('Investor DNA');self.reply(self.root('Investor DNA - Thread :thread:'));self.assertEqual(self.db.get(1)['status'],'Ready for Review')
    def test_fetch_uncached_parent(self):
        self.assign();root=self.event('old')['ts'];e=self.event('https://f.io/render1',root=root);client=Mock();client.conversations_history.return_value={'messages':[{'ts':root,'text':'TBSB0065 - Epic Games - Thread :thread:'}]};self.receive(e,client);self.assertEqual(self.db.get(1)['status'],'Ready for Review')
    def test_closed_task_thread_not_reused(self):
        self.assign();root=self.root();self.reply(root);self.cmd('approve',['CV-1']);self.assign();self.reply(root,'https://f.io/render2');self.assertEqual(self.db.get(2)['status'],'Assigned')
    def test_ambiguous_code(self):
        self.assign();self.assign('TBSB0065 - second task');self.reply(self.root());self.assertEqual([t['status'] for t in self.db.rows()],['Assigned','Assigned']);self.assertTrue(any(n['kind']=='shared_review_alert' for n in self.db.pending()))
    def test_root_link(self):
        self.assign();self.receive(self.event('<https://f.io/render1|TBSB0065 - Epic Games V1>'));self.assertEqual(self.db.get(1)['status'],'Ready for Review')
    def test_reassignment_thread_retains_correct_owner(self):
        self.assign();root=self.root();self.reply(root);self.cmd('reassign',['CV-1',self.b,'changed editor']);self.reply(root,'https://f.io/render2');self.assertEqual(self.db.get(1)['status'],'Assigned');self.reply(root,'https://f.io/render2',self.b);self.assertEqual(self.db.get(1)['status'],'Ready for Review')
    def test_unmatched_alert(self):
        self.assign();self.reply(self.root('TBSB0000 - Other'));self.assertEqual(self.db.get(1)['status'],'Assigned');self.assertTrue(any(n['kind']=='shared_review_alert' for n in self.db.pending()))
    def test_manual_submission_same_link_does_not_increment(self):
        self.assign();root=self.root();self.cmd('submit',['CV-1','https://f.io/render1'],self.a);self.reply(root);self.assertEqual(self.db.get(1)['version'],1)
    def test_stale_event_after_reassignment(self):
        self.assign();root=self.root();e=self.event('https://f.io/render1',root=root);self.dt+=timedelta(seconds=15);self.cmd('cancel',['CV-1','cancelled']);self.assign();self.receive(e);self.assertEqual(self.db.get(2)['status'],'Assigned')
    def test_second_matching_thread_updates_existing_task(self):
        self.assign();r1=self.root();self.reply(r1);r2=self.root();self.reply(r2,'https://f.io/render2')
        self.assertEqual(self.db.get(1)['version'],2)
        self.assertEqual(self.db.db.execute('SELECT COUNT(*) FROM single_review_threads WHERE task_id=1').fetchone()[0],2)
        self.reply(r1,'https://f.io/render3');self.assertEqual(self.db.get(1)['version'],3)
    def test_old_link_in_other_thread_does_not_create_version(self):
        self.assign();r1=self.root();self.reply(r1);r2=self.root();self.reply(r2,'https://f.io/render2');self.reply(r1)
        self.assertEqual(self.db.get(1)['version'],2);self.assertEqual(self.db.get(1)['render'],'https://f.io/render2')
    def test_unmatched_new_thread_does_not_bind(self):
        self.assign();self.reply(self.root());self.reply(self.root('TBSB9999 - Other'),'https://f.io/render2');self.assertEqual(self.db.get(1)['version'],1)
    def test_old_thread_event_after_new_thread_ignored(self):
        self.assign();r1=self.root();self.reply(r1);old=self.event('https://f.io/late',root=r1);r2=self.root();self.reply(r2,'https://f.io/render2');self.receive(old);self.assertEqual(self.db.get(1)['render'],'https://f.io/render2')
    def test_thread_owned_by_different_task_not_transferred(self):
        self.assign();r1=self.root();self.reply(r1);self.cmd('approve',['CV-1']);self.assign();self.reply(r1,'https://f.io/render2');self.assertEqual(self.db.get(2)['status'],'Assigned');self.reply(self.root(),'https://f.io/render2');self.assertEqual(self.db.get(2)['status'],'Ready for Review')
    def test_two_open_same_code_do_not_change_bound_task(self):
        self.assign();r1=self.root();self.reply(r1);self.assign();self.reply(r1,'https://f.io/render2');self.assertEqual(self.db.get(1)['version'],1);self.assertEqual(self.db.get(2)['status'],'Assigned')
    def test_migration_preserves_existing_bindings(self):
        import tempfile, sqlite3
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            path=str(Path(folder)/'tasks.sqlite3');old=Tracker(path)
            old.command('a',self.admin,'assign',[self.a,'P','TBSB0065 - Epic Games','P0','none'],True,True)
            old.db.execute('DROP TABLE single_review_threads');old.db.execute('CREATE TABLE single_review_threads(channel TEXT NOT NULL,thread TEXT NOT NULL,task_id INTEGER NOT NULL UNIQUE REFERENCES tasks(id),last_review_ts TEXT NOT NULL,PRIMARY KEY(channel,thread))')
            old.db.execute('INSERT INTO single_review_threads VALUES(?,?,?,?)',(self.ch,'100.001',1,'100.002'));old.db.commit();old.db.close()
            migrated=Tracker(path)
            try:
                self.assertEqual(tuple(migrated.db.execute('SELECT * FROM single_review_threads').fetchone()),(self.ch,'100.001',1,'100.002'))
                migrated.db.execute('INSERT INTO single_review_threads VALUES(?,?,?,?)',(self.ch,'200.001',1,'200.002'));migrated.db.commit()
                self.assertEqual(migrated.db.execute('SELECT COUNT(*) FROM single_review_threads').fetchone()[0],2)
                self.assertEqual(migrated.db.execute('PRAGMA foreign_key_check').fetchall(),[])
            finally:migrated.db.close()
            again=Tracker(path)
            try:self.assertEqual(again.db.execute('SELECT COUNT(*) FROM single_review_threads').fetchone()[0],2)
            finally:again.db.close()
if __name__=='__main__':unittest.main()
