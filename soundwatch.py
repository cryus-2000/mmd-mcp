"""Print every System Sounds event (peak > 0.05) for N seconds with the running python scripts."""
import sys, time, comtypes, psutil
from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
comtypes.CoInitialize()
dur = float(sys.argv[1]) if len(sys.argv) > 1 else 20
t0 = time.time(); last = 0; n = 0
while time.time() - t0 < dur:
    for s in AudioUtilities.GetAllSessions():
        if s.ProcessId == 0:
            try:
                v = s._ctl.QueryInterface(IAudioMeterInformation).GetPeakValue()
            except Exception:
                continue
            if v > 0.05 and time.time() - last > 0.8:
                last = time.time(); n += 1
                print(f"{time.time()-t0:6.1f}s system sound peak {v:.2f}", flush=True)
    time.sleep(0.01)
print("events:", n)
