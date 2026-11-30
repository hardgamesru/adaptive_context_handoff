import unittest
from tests import test_workspace as fixtures
from ach.pilot import DiagnosticBroker,source_observation
from memory import digest


class DiagnosticTests(unittest.TestCase):
    git=fixtures.WorkspaceTests.git
    def setUp(self):
        fixtures.WorkspaceTests.setUp(self)
        self.base=DiagnosticBroker(self.repo,self.runner,localized=True)
    def test_read_only_capabilities_and_runtime_denial(self):
        names={t['name'] for t in self.base.schemas()}
        self.assertEqual(names,DiagnosticBroker.allowed)
        before=self.repo.state()
        for tool,args in [('replace_text',{'path':'src/pkg/a.py','old_text':'return 1','new_text':'return 9','expected_sha256':dict(before.manifest)['src/pkg/a.py']}),('poc_write_file',{'path':'src/pkg/new.py','content':'x=1','expected_sha256':None})]:
            self.assertFalse(self.base.dispatch(tool,args)['success'])
        self.assertEqual(before,self.repo.state())
    def test_distinct_actual_ranges_only(self):
        state=self.repo.state();keys=set()
        for start in (1,1,2):
            args={'path':'src/pkg/a.py','start_line':start,'end_line':start}
            response=self.base.dispatch('poc_read_file',args)
            keys.add(source_observation(self.repo,'poc_read_file',args,response,state))
        self.assertEqual(len(keys),2)
        for tool,args in [('poc_search_text',{'query':'return'}),('poc_read_file',{'path':'tests/test_a.py'}),('poc_read_file',{'path':'src/pkg/a.py','start_line':100,'end_line':100})]:
            response=self.base.dispatch(tool,args)
            self.assertIsNone(source_observation(self.repo,tool,args,response,state))
