from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parents[1] / "research"))
from capture_parent_entry_probe import (BASE_ROUTES, COMMON_ENTRY, BASE_ENTRY_BYTES, OneShotLifecycle, extract_candidate, probe_plan, validate_candidate, validate_extent, verify_code_fingerprint)

def test_routes_distinguish_source_and_call_boundary_register():
    assert [(r.call_site, r.source_register, r.argument_register) for r in BASE_ROUTES] == [(0x006C5D50,"r5","r0"),(0x006C5E04,"r5","r0"),(0x0070AB48,"r7","r0"),(0x0071A458,"r4","r0")]
    assert extract_candidate(BASE_ROUTES[2], {"r0":0x08200000,"r7":3}) == 0x08200000
    assert extract_candidate(BASE_ROUTES[2], {"r7":0x08200000}, at_call_boundary=False) == 0x08200000

def test_bounded_candidate_validation_is_not_identity_or_outcome_proof():
    p=0x08200000
    def read(a,n): return bytes(n)
    result=validate_candidate(p,read,mapped_ranges=[(p,p+0x4467)],sample_timestamp=2,previous_timestamp=1)
    assert result["valid"] and result["identity_verified"] is False and result["outcome_verified"] is False
    assert result["full_extent_read"] is False

def test_rejects_bad_pointer_stale_or_failed_reads():
    assert extract_candidate(BASE_ROUTES[0], {"r0":3}) is None
    assert validate_candidate(0x07000000,lambda a,n:bytes(n))["valid"] is False
    assert validate_candidate(0x08200000,lambda a,n:bytes(n),sample_timestamp=1,previous_timestamp=1)["reason"] == "stale-observation"
    assert validate_candidate(0x08200000,lambda a,n:b"x")["valid"] is False
    assert validate_extent(0x08200000,lambda a,n:b"x")["valid"] is False

def test_dormant_plan_and_cleanup_lifecycle():
    plan=probe_plan()
    assert plan["entry"]==COMMON_ENTRY.entry and plan["argument_register"]=="r0"
    assert plan["activation_required"] and plan["guest_instruction_modified"] and not plan["safe_to_activate_automatically"]
    assert verify_code_fingerprint(BASE_ENTRY_BYTES)
    life=OneShotLifecycle(); assert life.arm(b"abcd",fingerprint_ok=True); assert life.stopped({"r0":0x08200000}); life.cleanup(); life.cleanup(); assert life.state=="REMOVED"; assert life.resume(); assert life.state=="RESUMED"

def test_lifecycle_rejects_bad_fingerprint_and_resume_before_cleanup():
    life=OneShotLifecycle(); assert not life.arm(b"abcd",fingerprint_ok=False); assert life.error
    life=OneShotLifecycle(); assert not life.resume(); assert life.error=="resume-before-cleanup"
