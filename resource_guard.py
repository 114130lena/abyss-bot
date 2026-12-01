"""Lightweight Linux resource guard for optional work only."""
import time
from pathlib import Path

def memory_pressure(path=Path("/proc/meminfo")):
    values={}
    try:
        for line in path.read_text().splitlines():
            key,value=line.split(":",1)
            values[key]=int(value.split()[0])
        total=values["MemTotal"]
        return 100*(1-values["MemAvailable"]/total) if total>0 else None
    except (OSError,ValueError,KeyError,IndexError):
        return None

def cpu_ticks(path=Path("/proc/stat")):
    try:
        v=[int(x) for x in path.read_text().splitlines()[0].split()[1:9]]
        return sum(v),v[3]+v[4]
    except (OSError,ValueError,IndexError):
        return None

def cpu_pressure(interval=1):
    a=cpu_ticks()
    time.sleep(interval)
    b=cpu_ticks()
    if not a or not b or b[0]<=a[0]:
        return None
    return max(0,min(100,100*(1-(b[1]-a[1])/(b[0]-a[0]))))

def allow_background():
    """Two samples; fail closed for optional work, never stop alert workers."""
    for _ in range(2):
        memory=memory_pressure()
        cpu=cpu_pressure()
        if memory is None or cpu is None or memory>=85 or cpu>=80:
            return False
    return True
