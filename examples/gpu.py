"""Check CUDA driver visibility and execute a device memory operation using libcuda."""

import ctypes
import os

from labkit import Experiment


def checked(code):
    if code != 0:
        raise RuntimeError(f"CUDA driver API returned {code}")


with Experiment.from_environment() as exp:
    driver = ctypes.CDLL("libcuda.so.1")
    checked(driver.cuInit(0))
    count = ctypes.c_int()
    checked(driver.cuDeviceGetCount(ctypes.byref(count)))
    assert count.value == exp.resources["gpus"] == 1
    device = ctypes.c_int()
    checked(driver.cuDeviceGet(ctypes.byref(device), 0))
    context = ctypes.c_void_p()
    checked(driver.cuDevicePrimaryCtxRetain(ctypes.byref(context), device))
    try:
        checked(driver.cuCtxSetCurrent(context))
        pointer = ctypes.c_uint64()
        checked(driver.cuMemAlloc_v2(ctypes.byref(pointer), ctypes.c_size_t(64)))
        try:
            checked(driver.cuMemsetD8_v2(pointer, 37, ctypes.c_size_t(64)))
            host = (ctypes.c_ubyte * 64)()
            checked(driver.cuMemcpyDtoH_v2(host, pointer, ctypes.c_size_t(64)))
            if list(host) != [37] * 64:
                raise RuntimeError("unexpected device readback")
        finally:
            checked(driver.cuMemFree_v2(pointer))
    finally:
        checked(driver.cuDevicePrimaryCtxRelease_v2(device))
    exp.log(step=0, metrics={"visible_devices": count.value})
    print(os.environ["CUDA_VISIBLE_DEVICES"], flush=True)
