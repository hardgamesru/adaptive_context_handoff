import copy
import unittest
from ach_v03.controller import ROOT,read,validate_template
from ach_v03.qualification import classify


class SimplifiedGateTests(unittest.TestCase):
    def test_nested_errors_do_not_override_parsed_targets(self):
        expected={'FAIL_TO_PASS':['f'],'PASS_TO_PASS':['p']}
        report={'resolved':False,'infra_failure':False,'tests_status':{'FAIL_TO_PASS':{'success':[],'failure':['f']},'PASS_TO_PASS':{'success':['p'],'failure':[]}}}
        raw={'officialResult':['fixture',{'fixture':report}]}
        for text in ('ImportError','ModuleNotFoundError','ERROR collecting','INTERNALERROR','no tests ran'):
            self.assertEqual(classify(raw,text,'fixture',expected,{'f':'FAILED','p':'PASSED'})['status'],'PASS')
        self.assertEqual(classify(raw,'','fixture',expected,{'p':'PASSED'})['status'],'BLOCKED')
        self.assertEqual(classify(raw,'','fixture',{}, {})['status'],'BLOCKED')
        report['infra_failure']=True
        self.assertEqual(classify(raw,'','fixture',expected,{'f':'FAILED','p':'PASSED'})['status'],'BLOCKED')
    def test_partial_batches_and_historical_profile(self):
        template=read(ROOT/'final_study/FINAL_SERIES_TEMPLATE.json');validate_template(template)
        for n in range(1,7):
            p=copy.deepcopy(template);p['version']='final-partial-batch-v2';p['entries']=p['entries'][:n];validate_template(p)
        p['entries'][1]['order']=p['entries'][0]['order']
        with self.assertRaises(ValueError):validate_template(p)
        p=copy.deepcopy(template);p.update(version='final-partial-batch-v2',methods=['B4-v02','M1-v03']);p['entries']=p['entries'][:1];p['entries'][0]['order']=p['methods'];validate_template(p)
        p['entries']=[]
        with self.assertRaises(ValueError):validate_template(p)
