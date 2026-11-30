"""Pure pilot guards/diagnostics. No RPCs, model calls or matcher changes."""
import math
from memory import digest


class ResourceStop(RuntimeError):
    def __init__(self,message,snapshot=None):
        super().__init__(message)
        self.snapshot=snapshot


def rate_snapshot(result, reserve=20, reserve_window_minutes=None):
    if result.get('ordinaryUsageAllowed') is not True:
        raise ResourceStop('Included usage unavailable or unknown')
    windows=[]
    def visit(value):
        if isinstance(value,dict):
            if 'usedPercent' in value:
                used,minutes=value['usedPercent'],value.get('windowDurationMins')
                if (type(used) not in (int,float) or not math.isfinite(used) or not 0<=used<=100
                        or type(minutes) is not int or minutes<=0):
                    raise ResourceStop('Unknown rate window')
                row={'usedPercent':used,'remainingPercent':100-used,'windowDurationMins':minutes}
                if row not in windows:windows.append(row)
            for item in value.values():visit(item)
        elif isinstance(value,list):
            for item in value:visit(item)
    visit(result)
    enforced=windows if reserve_window_minutes is None else [w for w in windows if w['windowDurationMins']==reserve_window_minutes]
    if not windows or not enforced or any(w['remainingPercent']<=0 for w in windows) or any(w['remainingPercent']<reserve for w in enforced):
        raise ResourceStop('Insufficient or unknown included reserve',{'ordinaryUsageAllowed':True,'windows':windows,'minimumReservePercent':reserve})
    return {'ordinaryUsageAllowed':True,'windows':windows,'minimumReservePercent':reserve,**({'reserveWindowDurationMins':reserve_window_minutes} if reserve_window_minutes is not None else {})}


def initial_diagnostic(expected, observed):
    """Only public input structure, lengths/hashes and comparisons; no raw text."""
    def shape(item):
        text=item.get('text')
        return {'keys':sorted(item),'type':item.get('type'),
            'textBytes':len(text.encode()) if isinstance(text,str) else None,
            'textHash':digest(text.encode()) if isinstance(text,str) else None,
            'extraFields':{k:{'type':type(v).__name__,'length':len(v) if isinstance(v,(list,dict,str)) else None}
                           for k,v in item.items() if k not in ('type','text')}}
    valid=isinstance(observed,list) and all(isinstance(x,dict) for x in observed)
    actual=observed if valid else []
    return {'exact':expected==observed,'expected':[shape(x) for x in expected],
        'observed':[shape(x) for x in actual],
        'sameOrderedTypeAndText':valid and [(x.get('type'),x.get('text')) for x in expected]==[(x.get('type'),x.get('text')) for x in actual],
        'matcherChanged':False}
