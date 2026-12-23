from renderer.job_files.deploy_event import deploy_event

SHA = "abcd1234" * 5


def test_a_successful_deploy_carries_no_duration():
    assert deploy_event("a,b", SHA, source="promote") == (
        "event=deploy services=a,b sha=abcd1234 result=ok source=promote"
    )


def test_a_failed_deploy_carries_its_result_and_whole_seconds():
    assert deploy_event("sonarr", SHA, "fail", duration_s=61.9, source="flux") == (
        "event=deploy services=sonarr sha=abcd1234 result=fail duration_s=61 source=flux"
    )
