"""ORAS encounter selection, independent of ball navigation and throwing."""

def should_catch(*, shiny, auto_catch, catch_every, ivs=None,
                 minimum_iv=None, minimum_total=None):
    if type(shiny) is not bool:
        raise RuntimeError('ORAS_SHINY_STATUS_UNVERIFIED')
    if shiny:
        if not auto_catch:
            raise RuntimeError('SHINY_FOUND — Auto Catch is off')
        return True
    if not auto_catch:
        return False
    if catch_every:
        return True
    # Disabled criteria are absent, not successful matches. With both IV
    # controls disabled this is strictly shiny-only capture.
    if minimum_iv is None and minimum_total is None:
        return False
    values = tuple(ivs.values()) if isinstance(ivs, dict) else tuple(ivs or ())
    if len(values) != 6 or any(type(v) is not int or not 0 <= v <= 31 for v in values):
        raise RuntimeError('ORAS_IVS_UNVERIFIED')
    if minimum_iv is not None and (type(minimum_iv) is not int or not 0 <= minimum_iv <= 31):
        raise ValueError('Minimum IV must be 0..31')
    if minimum_total is not None and (type(minimum_total) is not int or not 0 <= minimum_total <= 186):
        raise ValueError('Minimum total IV must be 0..186')
    return ((minimum_iv is not None and all(v >= minimum_iv for v in values)) or
            (minimum_total is not None and sum(values) >= minimum_total))
