import subprocess
import unittest
from unittest.mock import patch
from ach.pilot_runtime import windows_identity_sid


class WindowsIdentityEncodingTests(unittest.TestCase):
    def test_native_codepages_and_quoted_username(self):
        sid='S-1-5-21-1001'
        for username in ('machine\\Андрей','machine\\name,quoted'):
            for encoding in ('cp866','cp1251','utf-8'):
                data=('"'+username+'","'+sid+'"\r\n').encode(encoding)
                result=subprocess.CompletedProcess([],0,stdout=data,stderr=b'\xa0')
                with self.subTest(encoding=encoding,username=username),patch('ach.pilot_runtime.subprocess.run',return_value=result) as run:
                    self.assertEqual(windows_identity_sid(),sid)
                    self.assertIs(run.call_args.kwargs['text'],False)
                    self.assertNotIn('encoding',run.call_args.kwargs)

    def test_original_invalid_utf8_byte(self):
        data=b'"machine\\\xa0name","S-1-5-21-1001"\r\n'
        with self.assertRaises(UnicodeDecodeError):data.decode('utf-8')
        with patch('ach.pilot_runtime.subprocess.run',return_value=subprocess.CompletedProcess([],0,data,b'\xa0')):
            self.assertEqual(windows_identity_sid(),'S-1-5-21-1001')

    def test_invalid_identity_fails_closed(self):
        for data in (b'',b'"name","not-a-sid"',b'"a","S-1-5"\n"b","S-1-6"'):
            with self.subTest(data=data),patch('ach.pilot_runtime.subprocess.run',return_value=subprocess.CompletedProcess([],0,data,b'')),self.assertRaises(ValueError):
                windows_identity_sid()

    def test_native_failure_remains_failure(self):
        failure=subprocess.CalledProcessError(1,['whoami'],output=b'',stderr=b'\xa0')
        with patch('ach.pilot_runtime.subprocess.run',side_effect=failure),self.assertRaises(subprocess.CalledProcessError):
            windows_identity_sid()
