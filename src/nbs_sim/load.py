from .plugins import resolve
from copy import deepcopy


def createIOCDevice(device_key, info, cls=None, parent=None, **kwargs):
    """
    Instantiate a device with given information.

    Parameters
    ----------
    device_key : str
        The key identifying the device.
    info : dict
        The information dictionary for the device.
    cls : type, optional
        The class to instantiate the device with. If not provided, it will be resolved from the info dictionary.
    namespace : dict, optional
        The namespace to add the instantiated device to.

    Returns
    -------
    object
        The instantiated device.
    """
    device_info = deepcopy(info)
    if cls is not None:
        device_info.pop("_target", None)
    elif device_info.get("_target", None) is not None:
        cls = resolve(device_info.pop("_target"))
    else:
        raise KeyError("Could not find '_target' in {}".format(device_info))

    popkeys = [key for key in device_info if key.startswith("_")]
    for key in popkeys:
        device_info.pop(key)

    prefix = device_info.pop("prefix", "")
    print(f"Loading {prefix}")
    device = cls(prefix, parent=parent, **device_info)
    # The device's node in the beam map, for nbs_sim.sdk.beam_for
    device.beam_node = info.get("_node")
    if parent is not None:
        parent.pvdb.update(**device.pvdb)
        effects = getattr(parent, "effects", None)
        if effects is not None:
            effects.collect(device_key, device)
    return device
