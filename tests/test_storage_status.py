import subprocess,unittest
from unittest.mock import patch
from main_study.storage_status import inspect


class StorageStatusTests(unittest.TestCase):
    def test_default_no_subprocess(self):
        with patch('main_study.storage_status.subprocess.run') as call:
            result=inspect([]);call.assert_not_called();self.assertIsNone(result['dockerSystemDf'])
    def test_docker_is_only_system_df(self):
        with patch('main_study.storage_status.subprocess.run',return_value=subprocess.CompletedProcess([],0,b'Images 123',b'')) as call:
            self.assertEqual(inspect([],docker=True)['dockerProbeStatus'],'PASS');self.assertEqual(call.call_args.args[0],['docker','system','df'])
    def test_timeout_and_missing_disk_unknown(self):
        with patch('main_study.storage_status.shutil.disk_usage',side_effect=OSError()),patch('main_study.storage_status.subprocess.run',side_effect=subprocess.TimeoutExpired('docker',10)):
            result=inspect(['missing'],docker=True);self.assertIsNone(result['disks'][0]['freeGiB']);self.assertIsNone(result['dockerSystemDf'])
