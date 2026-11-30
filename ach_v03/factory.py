"""Explicit three-method composition; no experiment runner or implicit live flag."""
from ach.capture import Capture
from ach.broker import IntegratedBroker
from ach.session import Session
from ach.workspace import PythonWorkspaceBroker
from memory import Policy
from memory_v03 import Policy03,extract03
from .adapters import Capture03,Broker03,Session03


def assemble(method,*,repository,runner,capture_directory,task_id,checkpoint_id,legacy_store,l1,config,events=(),metadata=None,barrier=None,switches=None,semantic_store=None):
    if method not in ('B4-v02','M1-v02','M1-v03'):raise ValueError('Unknown method')
    base=PythonWorkspaceBroker(repository,runner,localized=True)
    if method.endswith('v02'):
        policy=Policy('B4' if method.startswith('B4') else 'M1',legacy_store,l1,repository.state(),config,task_id=task_id,checkpoint_id=checkpoint_id)
        capture=Capture(task_id,repository,capture_directory);capture.coverage_metadata=True
        return IntegratedBroker(base,repository,capture,policy),Session
    kwargs={} if switches is None else {'switches':switches}
    store=semantic_store if semantic_store is not None else extract03(events,task_id=task_id,checkpoint_id=checkpoint_id,barrier=barrier,allowed_paths=repository.paths,metadata=metadata,cap=config.max_record_bytes,**kwargs)
    policy=Policy03('M1',store,l1,repository.state(),config,task_id=task_id,checkpoint_id=checkpoint_id,**kwargs)
    capture=Capture03(task_id,repository,capture_directory)
    return Broker03(base,repository,capture,policy),Session03
