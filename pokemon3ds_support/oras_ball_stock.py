"""Presentation of stable ORAS inventory; never authorizes an input."""
from .encounter_catching import ORAS_BALLS

def display_quantities(snapshot):
    if (snapshot.get('status') != 'ORAS_BALL_INVENTORY_STABLE' or
            snapshot.get('stable') is not True or
            not isinstance(snapshot.get('inventory'), dict)):
        return {}
    inventory = snapshot['inventory']
    if any(type(value) is not int or value < 0 for value in inventory.values()):
        return {}
    # The verified pocket reader omits zero-stock records.
    return {name: inventory.get(name, 0) for name in ORAS_BALLS}
