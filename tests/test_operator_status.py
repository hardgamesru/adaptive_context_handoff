import json,tempfile,unittest
from pathlib import Path
from memory import digest
from main_study.run_status import status


class OperatorStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.run=self.root/'pilot_artifacts/run';self.run.mkdir(parents=True)
        (self.root/'code.py').write_text('x=1');(self.root/'protocol.md').write_text('frozen')
        self.c={'branchOrder':['M1','B4'],'maxTurnStarts':1,'codeHashes':{'code.py':digest(b'x=1')},'candidate':{'protocolFiles':{'protocol.md':digest(b'frozen')}}}
        self.s={'status':'QUOTA_STOP','configHash':digest(self.c),'turnStarts':0,'acceptedTurnStarts':0,'stages':{n:{'status':'pending','turnAttempted':False} for n in ('predecessor','M1','B4')}}
        self.write()
    def write(self):
        for name,value in [('config',self.c),('state',self.s)]:(self.run/(name+'.json')).write_text(json.dumps(value))
    def inspect(self):return status(self.run,root=self.root,probe=lambda _:False)
    def test_pending_no_writes_no_quota_claim(self):
        before=(self.run/'state.json').read_bytes();r=self.inspect();self.assertTrue(r['structuralContinuationPossible']);self.assertIn('NOT CHECKED',r['liveQuota']);self.assertEqual(before,(self.run/'state.json').read_bytes())
    def test_failed_consumed_never_resumable(self):
        self.s.update(status='FAILED',turnStarts=1,acceptedTurnStarts=1);self.s['stages']['predecessor']['turnAttempted']=True;self.write();self.assertFalse(self.inspect()['structuralContinuationPossible'])
    def test_inherited_stages_not_counted_as_new(self):
        for n in ('predecessor','M1'):self.s['stages'][n].update(status='evaluated',turnAttempted=True,inheritedFromRun='old')
        self.s['stages']['predecessor']['checkpointEligible']=True;self.write();r=self.inspect();self.assertTrue(r['structuralContinuationPossible']);self.assertEqual(r['nextStage'],'B4');self.assertEqual(r['acceptedNewTurns'],0)
    def test_stale_lock_is_not_removed(self):
        (self.run/'controller.lock').write_text('123');r=self.inspect();self.assertFalse(r['structuralContinuationPossible']);self.assertTrue((self.run/'controller.lock').exists())
    def test_code_and_config_tampering(self):
        (self.root/'code.py').write_text('changed');self.assertFalse(self.inspect()['structuralContinuationPossible'])
        self.c['maxTurnStarts']=3;self.write();self.assertFalse(self.inspect()['configHashValid'])
    def test_external_artifact_not_read(self):
        self.s['stages']['predecessor']['lastAttempt']='../../foreign';self.write();self.assertTrue(any('outside' in w for w in self.inspect()['warnings']))
    def test_bad_counters_fail_closed(self):
        self.s['acceptedTurnStarts']=2;self.write();self.assertFalse(self.inspect()['structuralContinuationPossible'])
    def test_outside_run_rejected(self):
        with self.assertRaises(ValueError):status(self.root,root=self.root)


if __name__=='__main__':unittest.main()
