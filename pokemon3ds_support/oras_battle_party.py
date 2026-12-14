"""AS 1.4 native battle HP and replacement UI, bound to live PK6 identities.

Evidence: captures/oras_audit_20261110/hp_replacement and oras_audit_20261111.
Resident party-stat copies can be stale in battle; never use them for HP.
"""
from .pokemon import decode
from .oras_wild import AS_BATTLE_PROCESS, read_oras_party_snapshot


def _identity(row):
    return tuple(row[k] for k in ('species', 'pid', 'ec'))


def read_battle_party(read):
    def u(a):
        raw = read(a, 4)
        if len(raw) != 4: raise ValueError('short pointer')
        return int.from_bytes(raw, 'little')
    def ptr(a):
        v = u(a)
        if not 0x08000000 <= v < 0x09000000 or v % 4:
            raise ValueError('invalid pointer')
        return v
    try:
        if u(AS_BATTLE_PROCESS) != 0x7D85D0: raise ValueError('battle owner absent')
        party = ptr(AS_BATTLE_PROCESS + 0x28)
        if u(party) != 0x5DE4AC: raise ValueError('party owner')
        count = u(party + 0x178)
        if not 1 <= count <= 6: raise ValueError('party count')
        ids = read(0x08C81340, 4)
        resident = read_oras_party_snapshot(read, tid=int.from_bytes(ids[:2], 'little'),
                                           sid=int.from_bytes(ids[2:], 'little'))
        occupied = {r['slot']:r['decoded'] for r in resident['slots'] if r['checksum_valid']}
        rows = []
        for order in range(count):
            address = ptr(party + 0x160 + order * 4)
            raw = read(address, 0x20)
            obj = ptr(address)
            if u(obj) != 0x5DE89C: raise ValueError('PK6 object owner')
            core = ptr(obj + 4)
            pokemon = decode(read(core, 232))
            species = int.from_bytes(raw[0xC:0xE], 'little')
            maximum = int.from_bytes(raw[0xE:0x10], 'little')
            current = int.from_bytes(raw[0x10:0x12], 'little')
            level, slot = raw[0x18:0x1A]
            if (slot not in occupied or _identity(occupied[slot]) != _identity(pokemon)
                    or species != pokemon['species'] or not 1 <= level <= 100
                    or not 0 <= current <= maximum <= 714 or maximum == 0):
                raise ValueError('battle/resident identity or stats mismatch')
            rows.append(dict(slot=slot, address=address, pk6_address=core,
                             decoded=pokemon, current_hp=current, max_hp=maximum,
                             level=level, healthy=current > 0 and not pokemon['egg']))
        if {r['slot'] for r in rows} != set(occupied) or len(rows) != len(occupied):
            raise ValueError('party roster mismatch')
        if u(AS_BATTLE_PROCESS + 0x28) != party: raise ValueError('owner changed')
        return dict(status='AS_BATTLE_PARTY_VERIFIED', owner=party, rows=rows,
                    active_slot=rows[0]['slot'], input_authorized=False)
    except (ValueError, KeyError, IndexError, TypeError, OSError) as exc:
        return dict(status='UNKNOWN', reason=str(exc), input_authorized=False)


def read_replacement_ui(read):
    """Active owner + selected-row chain; retained inactive menu isn't authority."""
    def u(a): return int.from_bytes(read(a, 4), 'little')
    def ptr(a):
        v = u(a)
        if not 0x08000000 <= v < 0x09000000 or v % 4: raise ValueError('invalid pointer')
        return v
    try:
        party = read_battle_party(read)
        if party['status'] != 'AS_BATTLE_PARTY_VERIFIED': raise ValueError(party.get('reason'))
        parent = ptr(AS_BATTLE_PROCESS + 0x34)
        if u(parent) != 0x5DE4AC or u(parent + 0xD4) != 0x7D87E0: raise ValueError('UI owner')
        owner = ptr(parent + 0xD4 + 0x190)
        menu = ptr(owner + 0x194)
        kind = u(menu)
        by_address = {r['address']: r for r in party['rows']}
        if kind == 0x7D8F28:
            selection = ptr(menu + 0x124)
            raw = read(selection, 0x18)
            if int.from_bytes(raw[0x10:0x14], 'little') != 7: raise ValueError('list selection shape')
            selected = raw[0x14]
            if selected > 6: raise ValueError('list selection index')
            rows = []
            for index in range(6):
                address = u(menu + 0xE4 + index * 8)
                if not address: continue
                if address not in by_address: raise ValueError('menu row not in battle party')
                rows.append({**by_address[address], 'menu_index':index})
            if {r['slot'] for r in rows} != {r['slot'] for r in party['rows']}:
                raise ValueError('menu roster mismatch')
            status = 'AS_REPLACEMENT_LIST_VERIFIED'
        elif kind == 0x7D8B80:
            selection = ptr(menu + 0xF4)
            raw = read(selection, 0x18)
            if int.from_bytes(raw[0x10:0x14], 'little') != 5: raise ValueError('detail selection shape')
            selected = raw[0x14]
            if selected > 4: raise ValueError('detail selection index')
            address = ptr(menu + 0xD4)
            if address not in by_address: raise ValueError('detail identity')
            rows = [by_address[address]]
            status = 'AS_REPLACEMENT_DETAIL_VERIFIED'
        else: raise ValueError('replacement menu is not active')
        if u(owner + 0x194) != menu: raise ValueError('menu changed')
        return dict(status=status, menu=menu, selection=selection, selected=selected,
                    rows=rows, party=party, input_authorized=False)
    except (ValueError, KeyError, IndexError, TypeError, OSError) as exc:
        return dict(status='UNKNOWN', reason=str(exc), input_authorized=False)


def replacement_step(current, target):
    if current not in range(6) or target not in range(6):
        raise ValueError('replacement cursor outside party grid')
    if current // 2 != target // 2:
        return 'DOWN' if current // 2 < target // 2 else 'UP'
    if current != target: return 'RIGHT' if target % 2 else 'LEFT'
    return None


def replace_fainted(read, press, stop, *, sleep, record=lambda event: None):
    """One bounded, state-driven replacement; never use restore or item actions."""
    from .oras_wild import read_as_fainted_menu_candidate, read_verified_as_battle_snapshot
    def check():
        if stop(): raise RuntimeError('USER_STOPPED')
    def observe():
        check()
        return read_replacement_ui(read)
    def wait(predicate, code):
        for _ in range(60):
            observation = observe()
            if predicate(observation): return observation
            sleep(.1)
        raise RuntimeError(code)
    def pulse(button):
        check(); press(button, hold=.1, abort=stop)
    check()
    party = read_battle_party(read)
    if party['status'] != 'AS_BATTLE_PARTY_VERIFIED':
        raise RuntimeError('FAINTED_PARTY_HEALTH_UNVERIFIED')
    if party['rows'][0]['current_hp'] != 0:
        raise RuntimeError('FAINTED_ACTIVE_HP_NOT_ZERO')
    if not any(r['healthy'] for r in party['rows']):
        raise RuntimeError('FAINTED_NO_HEALTHY_REPLACEMENT')
    record({'event':'REPLACEMENT_PARTY', 'party':party})
    ui = observe()
    if ui['status'] != 'AS_REPLACEMENT_LIST_VERIFIED':
        fainted = read_as_fainted_menu_candidate(read)
        if fainted.get('status') != 'AS_FAINTED_MENU_CANDIDATE' or fainted.get('selected_index') != 0:
            raise RuntimeError('FAINTED_MENU_UNVERIFIED')
        pulse('A')
        ui = wait(lambda o:o['status']=='AS_REPLACEMENT_LIST_VERIFIED', 'FAINTED_REPLACEMENT_MENU_UNVERIFIED')
    eligible = [r for r in ui['rows'] if r['healthy']]
    if not eligible: raise RuntimeError('FAINTED_NO_HEALTHY_REPLACEMENT')
    target = max(eligible, key=lambda r:r['current_hp'])
    identity = _identity(target['decoded'])
    for _ in range(6):
        ui = observe()
        if ui['status'] != 'AS_REPLACEMENT_LIST_VERIFIED': raise RuntimeError('FAINTED_MENU_OWNER_CHANGED')
        live = next((r for r in ui['rows'] if _identity(r['decoded']) == identity), None)
        if live is None or not live['healthy']: raise RuntimeError('FAINTED_TARGET_NO_LONGER_HEALTHY')
        current, desired = ui['selected'], live['menu_index']
        record({'event':'REPLACEMENT_CURSOR','observation':ui,'target_slot':live['slot']})
        if current == desired: break
        direction = replacement_step(current, desired)
        expected = current + {'UP':-2,'DOWN':2,'LEFT':-1,'RIGHT':1}[direction]
        menu = ui['menu']
        pulse(direction)
        wait(lambda o:o['status']=='AS_REPLACEMENT_LIST_VERIFIED' and o['menu']==menu and o['selected']==expected,
             'FAINTED_CURSOR_MOVE_UNVERIFIED')
    else: raise RuntimeError('FAINTED_CURSOR_TARGET_UNVERIFIED')
    pulse('A')
    ui = wait(lambda o:o['status']=='AS_REPLACEMENT_DETAIL_VERIFIED', 'FAINTED_DETAIL_UNVERIFIED')
    if ui['selected'] != 0 or not ui['rows'][0]['healthy'] or _identity(ui['rows'][0]['decoded']) != identity:
        raise RuntimeError('FAINTED_SWITCH_SELECTION_UNVERIFIED')
    record({'event':'REPLACEMENT_SWITCH_READY','observation':ui})
    pulse('A')
    for _ in range(100):
        check()
        battle = read_verified_as_battle_snapshot(read)
        if battle.get('status') == 'AS_WILD_BATTLE_VERIFIED':
            after = read_battle_party(read)
            if after['status']=='AS_BATTLE_PARTY_VERIFIED' and after['rows'][0]['healthy'] and _identity(after['rows'][0]['decoded'])==identity:
                record({'event':'REPLACEMENT_VERIFIED','party':after})
                return battle
        sleep(.1)
    raise RuntimeError('FAINTED_SWITCH_UNVERIFIED')
