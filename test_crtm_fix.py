import numpy as np
import logging
import crtm_helper
import os
logging.basicConfig(level=logging.INFO)
def test():
    if not crtm_helper.is_available(): return
    nlev = 5; ncol = 1
    profiles = {
        'p': np.array([[1000, 800, 600, 400, 200]], dtype=np.float64),
        't': np.array([[300, 290, 280, 260, 240]], dtype=np.float64),
        'q': np.array([[0.015, 0.01, 0.005, 0.001, 0.0]], dtype=np.float64),
        'ts': np.array([300.0], dtype=np.float64),
        'ps': np.array([1013.0], dtype=np.float64)
    }
    print("Running Test...")
    # Test Index 0 (First Channel) to be safe
    res = crtm_helper.compute_bt_for_channel(profiles, 0) 
    if res is not None: print(f"SUCCESS! BT = {res[0][0]:.2f} K")
    else: print("FAILURE")
if __name__ == "__main__": test()
