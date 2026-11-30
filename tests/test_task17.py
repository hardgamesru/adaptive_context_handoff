import unittest
from unittest.mock import Mock,patch
from ach.pilot import Guard
from ach.pilot_guard import rate_snapshot,ResourceStop

class Task17Tests(unittest.TestCase):
    def test_five_hour_reserve_amendment_keeps_exhaustion_guard(self):
        def rate(short=23,long=81):return {'ordinaryUsageAllowed':True,'windows':[{'usedPercent':short,'windowDurationMins':300},{'usedPercent':long,'windowDurationMins':10080}]}
        self.assertEqual(rate_snapshot(rate(),20,300)['reserveWindowDurationMins'],300)
        for r in (rate(81),rate(23,100),{'ordinaryUsageAllowed':True,'windows':[{'usedPercent':1,'windowDurationMins':10080}]}):
            with self.assertRaises(ResourceStop):rate_snapshot(r,20,300)
        with self.assertRaises(ResourceStop):rate_snapshot(rate(),20)
    def test_guard_uses_frozen_wall_limit_after_old_300_seconds(self):
        server=Mock();guard=Guard(server,None,{'wallSeconds':900},None,None,[]);guard.started=100
        with patch('ach.pilot.time.monotonic',return_value=500),patch('ach.pilot.bounded',side_effect=lambda s,f,t:f()):
            guard.request('thread/read')
        self.assertEqual(server.request.call_args.kwargs['timeout'],15)
    def test_guard_keeps_deadline_near_900(self):
        server=Mock();guard=Guard(server,None,{'wallSeconds':900},None,None,[]);guard.started=100
        with patch('ach.pilot.time.monotonic',return_value=999),patch('ach.pilot.bounded',side_effect=lambda s,f,t:f()):
            guard.request('thread/read')
        self.assertEqual(server.request.call_args.kwargs['timeout'],1)
