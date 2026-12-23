import pytest

from spiderfoot.quicklookup import (
    DnsConnector,
    HttpResourceConnector,
    IpApiConnector,
    JsonApiConnector,
    PhoneConnector,
    QuickLookupEngine,
    QuickLookupExecutor,
    QuickLookupStore,
    SourceOutcome,
    WhatsMyNameConnector,
    build_source_checks,
    classify_api_response,
    classify_wmn_response,
    normalize_target,
    select_wmn_sites,
    summarize_results,
)


class TestQuickLookupNormalization:
    def test_normalizes_an_unquoted_handle_as_a_username(self):
        target = normalize_target("  @Octocat  ")

        assert target.kind == "username"
        assert target.value == "octocat"

    @pytest.mark.parametrize(
        ("raw", "kind", "value", "domain", "handle"),
        [
            (" Person@Example.COM ", "email", "person@example.com", "example.com", "person"),
            ("Example.COM", "domain", "example.com", "example.com", None),
            ("1.1.1.1", "ip", "1.1.1.1", None, None),
            ("2606:4700:4700::1111", "ip", "2606:4700:4700::1111", None, None),
            ("+1 (415) 555-2671", "phone", "+14155552671", None, None),
            ("HTTPS://Example.COM/path?q=1", "url", "https://example.com/path?q=1", "example.com", None),
            (
                "https://github.com/Octocat?tab=repositories",
                "url",
                "https://github.com/octocat?tab=repositories",
                "github.com",
                "octocat",
            ),
            ('"octocat"', "username", "octocat", None, None),
        ],
    )
    def test_detects_supported_targets_and_derived_values(self, raw, kind, value, domain, handle):
        target = normalize_target(raw)

        assert (target.kind, target.value, target.domain, target.handle) == (kind, value, domain, handle)

    @pytest.mark.parametrize("raw", ["", "   ", "John Smith", "bad@email", "https://", "999.999.999.999"])
    def test_rejects_empty_or_ambiguous_targets(self, raw):
        with pytest.raises(ValueError):
            normalize_target(raw)


class TestQuickLookupOutcomeContract:
    def test_source_outcome_validates_status_and_preserves_evidence(self):
        outcome = SourceOutcome(
            source="GitHub (User)",
            status="found",
            evidence_url="https://github.com/octocat",
            http_status=200,
            detail="public profile",
            elapsed_ms=12,
            data={"login": "octocat"},
        )

        assert outcome.to_dict() == {
            "source": "GitHub (User)",
            "status": "found",
            "evidence_url": "https://github.com/octocat",
            "http_status": 200,
            "detail": "public profile",
            "elapsed_ms": 12,
            "data": {"login": "octocat"},
        }
        with pytest.raises(ValueError):
            SourceOutcome(source="GitHub (User)", status="missing")

    def test_summary_counts_every_state_and_marks_incomplete_coverage(self):
        results = [
            SourceOutcome(source="a", status="found").to_dict(),
            SourceOutcome(source="b", status="not_found").to_dict(),
            SourceOutcome(source="c", status="failed").to_dict(),
            SourceOutcome(source="d", status="blocked").to_dict(),
            SourceOutcome(source="e", status="not_checked").to_dict(),
            SourceOutcome(source="f", status="pending").to_dict(),
        ]

        summary = summarize_results(results)

        assert summary == {
            "counts": {
                "found": 1,
                "not_found": 1,
                "failed": 1,
                "blocked": 1,
                "not_checked": 1,
                "pending": 1,
            },
            "coverage_complete": False,
            "total": 6,
            "checked": 2,
        }


class TestQuickLookupStore:
    def test_job_and_source_results_survive_reopening_the_store(self, tmp_path):
        database = tmp_path / "quicklookup.sqlite3"
        store = QuickLookupStore(database)
        target = normalize_target("octocat")
        job_id = store.create_job(target, ["GitHub (User)", "Reddit"], mode="fast")

        pending = store.get_job(job_id)
        assert pending["status"] == "running"
        assert pending["summary"]["counts"]["pending"] == 2

        store.save_result(
            job_id,
            SourceOutcome(
                source="GitHub (User)",
                status="found",
                evidence_url="https://github.com/octocat",
                http_status=200,
                elapsed_ms=5,
                data={"login": "octocat"},
            ),
        )
        store.save_result(job_id, SourceOutcome(source="Reddit", status="blocked", http_status=429))
        store.finish_job(job_id)

        reopened = QuickLookupStore(database)
        job = reopened.get_job(job_id)
        assert job["status"] == "complete"
        assert job["target"] == {
            "kind": "username",
            "value": "octocat",
            "domain": None,
            "handle": None,
        }
        assert job["summary"]["counts"] == {
            "found": 1,
            "not_found": 0,
            "failed": 0,
            "blocked": 1,
            "not_checked": 0,
            "pending": 0,
        }
        assert job["summary"]["coverage_complete"] is False
        assert job["results"][0]["data"] == {"login": "octocat"}
        assert reopened.list_history()[0]["id"] == job_id


class TestResponseClassification:
    def test_rate_limits_are_blocked_and_gravatar_404_is_a_definitive_miss(self):
        assert classify_api_response(429, "rate limited") == "blocked"
        assert classify_api_response(404, "User not found", missing_statuses=(404,)) == "not_found"
        assert classify_api_response(500, "oops") == "failed"

    def test_wmn_expected_and_missing_signatures_are_deterministic(self):
        github = {
            "name": "GitHub (User)",
            "e_code": 200,
            "e_string": '"id":',
            "m_code": 404,
            "m_string": '"status": "404"',
        }
        assert classify_wmn_response(github, 200, '{"id": 1}') == "found"
        assert classify_wmn_response(github, 404, '{"status": "404"}') == "not_found"
        assert classify_wmn_response(github, 200, '{"message":"unexpected"}') == "failed"

    def test_reddit_anti_bot_challenge_is_never_a_definitive_miss(self):
        reddit = {
            "name": "Reddit",
            "e_code": 200,
            "e_string": 'aria-label="Profile information',
            "m_code": 200,
            "m_string": "Sorry, nobody on Reddit goes by that name.",
        }
        challenge = "<html><title>Reddit</title><p>Just a moment... verify you are human</p></html>"
        assert classify_wmn_response(reddit, 200, challenge) == "blocked"
        assert classify_wmn_response(reddit, 200, "unexpected new Reddit page") == "failed"
        assert classify_wmn_response(reddit, 200, reddit["m_string"]) == "not_found"


class TestQuickLookupExecutor:
    def test_exceptions_and_timeouts_are_failed_results_not_misses(self, tmp_path):
        store = QuickLookupStore(tmp_path / "executor.sqlite3")
        job_id = store.create_job(normalize_target("octocat"), ["found", "timeout", "error"])

        def found():
            return SourceOutcome(source="found", status="found")

        def timeout():
            raise TimeoutError("timed out")

        def error():
            raise RuntimeError("unexpected")

        QuickLookupExecutor(store).run(job_id, {"found": found, "timeout": timeout, "error": error})

        job = store.get_job(job_id)
        assert job["status"] == "complete"
        assert job["summary"]["counts"] == {
            "found": 1,
            "not_found": 0,
            "failed": 2,
            "blocked": 0,
            "not_checked": 0,
            "pending": 0,
        }

    def test_executor_never_exceeds_eight_concurrent_source_requests(self, tmp_path):
        import threading
        import time

        store = QuickLookupStore(tmp_path / "concurrency.sqlite3")
        names = [f"source-{index}" for index in range(24)]
        job_id = store.create_job(normalize_target("octocat"), names)
        lock = threading.Lock()
        active = 0
        maximum = 0

        def check(name):
            nonlocal active, maximum
            with lock:
                active += 1
                maximum = max(maximum, active)
            time.sleep(0.01)
            with lock:
                active -= 1
            return SourceOutcome(source=name, status="not_found")

        QuickLookupExecutor(store).run(job_id, {name: lambda name=name: check(name) for name in names})

        assert maximum <= 8
        assert store.get_job(job_id)["summary"]["counts"]["not_found"] == 24


class TestWhatsMyNameConnector:
    def test_fast_mode_reuses_high_signal_sites_and_full_mode_uses_every_valid_site(self):
        github = {"name": "GitHub (User)", "valid": True}
        random_site = {"name": "Random Site"}
        invalid = {"name": "Instagram", "valid": False}

        assert select_wmn_sites([github, random_site, invalid], "fast") == [github]
        assert select_wmn_sites([github, random_site, invalid], "full") == [github, random_site]

    def test_github_api_profile_is_found_with_pretty_evidence_url(self):
        from types import SimpleNamespace

        site = {
            "name": "GitHub (User)",
            "uri_check": "https://api.github.com/users/{account}",
            "uri_pretty": "https://github.com/{account}",
            "e_code": 200,
            "e_string": '"id":',
            "m_code": 404,
            "m_string": '"status": "404"',
            "headers": {"User-Agent": "WhatsMyName"},
        }

        class FakeHttp:
            def request(self, method, url, **kwargs):
                assert method == "GET"
                assert url == "https://api.github.com/users/octocat"
                assert kwargs["headers"]["User-Agent"] == "WhatsMyName"
                return SimpleNamespace(status_code=200, text='{"id": 1, "login": "octocat"}')

        outcome = WhatsMyNameConnector(site, FakeHttp()).check("octocat")

        assert outcome.status == "found"
        assert outcome.evidence_url == "https://github.com/octocat"
        assert outcome.http_status == 200
        assert outcome.elapsed_ms is not None

    def test_wmn_post_body_and_strip_bad_char_are_supported(self):
        from types import SimpleNamespace

        site = {
            "name": "LeetCode",
            "uri_check": "https://leetcode.com/graphql/",
            "uri_pretty": "https://leetcode.com/u/{account}/",
            "post_body": '{"variables":{"username":"{account}"}}',
            "strip_bad_char": ".",
            "headers": {"Content-Type": "application/json"},
            "e_code": 200,
            "e_string": '"username":',
            "m_code": 200,
            "m_string": '"matchedUser":null',
        }

        class FakeHttp:
            def request(self, method, url, **kwargs):
                assert method == "POST"
                assert kwargs["data"] == '{"variables":{"username":"octocat"}}'
                return SimpleNamespace(status_code=200, text='{"username":"octocat"}')

        outcome = WhatsMyNameConnector(site, FakeHttp()).check("octo.cat")

        assert outcome.status == "found"
        assert outcome.evidence_url == "https://leetcode.com/u/octocat/"


class TestJsonApiConnector:
    def test_otx_response_with_validation_and_pulse_info_is_found(self):
        from types import SimpleNamespace

        payload = {"validation": [], "pulse_info": {"count": 0}}

        class FakeHttp:
            def request(self, method, url, **kwargs):
                assert url == "https://otx.alienvault.com/api/v1/indicators/domain/example.com/general"
                return SimpleNamespace(status_code=200, text=__import__("json").dumps(payload))

        outcome = JsonApiConnector(
            source="AlienVault OTX",
            url="https://otx.alienvault.com/api/v1/indicators/domain/example.com/general",
            http_client=FakeHttp(),
            required_keys=("validation", "pulse_info"),
        ).check()

        assert outcome.status == "found"
        assert outcome.data == payload
        assert outcome.evidence_url == "https://otx.alienvault.com/api/v1/indicators/domain/example.com/general"

    def test_emailrep_rate_limit_is_blocked(self):
        from types import SimpleNamespace

        class FakeHttp:
            def request(self, method, url, **kwargs):
                return SimpleNamespace(status_code=429, text="Too Many Requests")

        outcome = JsonApiConnector(
            source="EmailRep",
            url="https://emailrep.io/person@example.com",
            http_client=FakeHttp(),
        ).check()

        assert outcome.status == "blocked"
        assert outcome.http_status == 429

    def test_gravatar_hashed_profile_404_is_definitive_miss(self):
        from types import SimpleNamespace

        class FakeHttp:
            def request(self, method, url, **kwargs):
                return SimpleNamespace(status_code=404, text="User not found")

        outcome = JsonApiConnector(
            source="Gravatar Email",
            url="https://secure.gravatar.com/hash.json",
            http_client=FakeHttp(),
            missing_statuses=(404,),
        ).check()

        assert outcome.status == "not_found"

    def test_debounce_definitive_false_is_a_successful_response(self):
        from types import SimpleNamespace

        class FakeHttp:
            def request(self, method, url, **kwargs):
                return SimpleNamespace(status_code=200, text='{"disposable":"false"}')

        outcome = JsonApiConnector(
            source="DeBounce",
            url="https://disposable.debounce.io?email=person@example.com",
            http_client=FakeHttp(),
            required_keys=("disposable",),
        ).check()

        assert outcome.status == "found"
        assert outcome.data == {"disposable": "false"}


class TestSourcePlanning:
    def test_domain_plan_uses_otx_instead_of_urlhaus(self):
        checks = build_source_checks(normalize_target("example.com"), "fast", [], object())

        assert set(checks) == {"Domain RDAP", "DNS", "Domain HTTP", "AlienVault OTX"}

    def test_email_plan_includes_specific_sources_and_derived_handle_checks(self):
        github = {
            "name": "GitHub (User)",
            "uri_check": "https://api.github.com/users/{account}",
            "e_code": 200,
            "e_string": '"id":',
            "m_code": 404,
            "m_string": '"status": "404"',
        }
        checks = build_source_checks(normalize_target("person@example.com"), "fast", [github], object())

        assert {"Email Syntax", "DNS", "Gravatar Email", "EmailRep", "DeBounce", "GitHub (User)"} <= set(checks)
        assert "Domain HTTP" not in checks

    def test_ip_phone_and_social_url_plans_cover_their_approved_sources(self):
        sites = [github for github in [{
            "name": "GitHub (User)",
            "uri_check": "https://api.github.com/users/{account}",
            "e_code": 200,
            "e_string": '"id":',
            "m_code": 404,
            "m_string": '"status": "404"',
        }]]

        assert set(build_source_checks(normalize_target("1.1.1.1"), "fast", [], object())) == {
            "IP RDAP", "ip-api",
        }
        assert set(build_source_checks(normalize_target("+14155552671"), "fast", [], object())) == {
            "Phone Validation",
        }
        url_checks = build_source_checks(normalize_target("https://github.com/octocat"), "fast", sites, object())
        assert {"URL Response", "Domain RDAP", "DNS", "Domain HTTP", "AlienVault OTX", "GitHub (User)"} <= set(
            url_checks
        )


class TestRemainingConnectors:
    def test_email_syntax_source_is_a_successful_offline_check(self):
        checks = build_source_checks(normalize_target("person@example.com"), "fast", [], object())

        outcome = checks["Email Syntax"]()

        assert outcome.status == "found"
        assert outcome.data == {"valid": True}

    def test_phone_validation_returns_offline_number_details(self):
        outcome = PhoneConnector().check("+14155552671")

        assert outcome.status == "found"
        assert outcome.data["valid"] is True
        assert "region" in outcome.data
        assert "carrier" in outcome.data

    def test_dns_nxdomain_is_a_definitive_miss(self):
        import dns.resolver

        class FakeResolver:
            def resolve(self, domain, record_type):
                raise dns.resolver.NXDOMAIN

        outcome = DnsConnector("example.com", resolver=FakeResolver()).check()

        assert outcome.status == "not_found"

    def test_http_resource_404_is_missing_and_challenge_is_blocked(self):
        from types import SimpleNamespace

        class FakeHttp:
            def __init__(self, response):
                self.response = response

            def request(self, method, url, **kwargs):
                return self.response

        missing = HttpResourceConnector(
            "URL Response", "https://example.com/missing", FakeHttp(SimpleNamespace(status_code=404, text="missing"))
        ).check()
        challenge = HttpResourceConnector(
            "URL Response",
            "https://www.reddit.com/user/octocat/",
            FakeHttp(SimpleNamespace(status_code=200, text="Just a moment... verify you are human")),
        ).check()

        assert missing.status == "not_found"
        assert challenge.status == "blocked"

    def test_ip_api_success_and_fail_payloads_are_distinguished(self):
        from types import SimpleNamespace

        class FakeHttp:
            def __init__(self, payload):
                self.payload = payload

            def request(self, method, url, **kwargs):
                return SimpleNamespace(status_code=200, text=__import__("json").dumps(self.payload))

        success = IpApiConnector("1.1.1.1", FakeHttp({"status": "success", "country": "Australia"})).check()
        failure = IpApiConnector("1.1.1.1", FakeHttp({"status": "fail", "message": "reserved range"})).check()

        assert success.status == "found"
        assert success.data["country"] == "Australia"
        assert failure.status == "not_found"


class TestQuickLookupEngine:
    @staticmethod
    def _completed(store, job_id):
        import time

        for _ in range(200):
            job = store.get_job(job_id)
            if job["status"] == "complete":
                return job
            time.sleep(0.005)
        raise AssertionError(f"lookup did not complete: {store.get_job(job_id)}")

    def test_phone_lookup_runs_on_demand_to_completion(self, tmp_path):
        store = QuickLookupStore(tmp_path / "engine-phone.sqlite3")
        engine = QuickLookupEngine(store, wmn_sites=[])

        job_id = engine.start("+14155552671")
        job = self._completed(store, job_id)

        assert job["results"][0]["source"] == "Phone Validation"
        assert job["results"][0]["status"] == "found"

    def test_username_engine_uses_wmn_github_connector(self, tmp_path):
        from types import SimpleNamespace

        github = {
            "name": "GitHub (User)",
            "uri_check": "https://api.github.com/users/{account}",
            "uri_pretty": "https://github.com/{account}",
            "e_code": 200,
            "e_string": '"id":',
            "m_code": 404,
            "m_string": '"status": "404"',
        }

        class FakeHttp:
            def request(self, method, url, **kwargs):
                return SimpleNamespace(status_code=200, text='{"id": 1, "login": "octocat"}')

        store = QuickLookupStore(tmp_path / "engine-user.sqlite3")
        engine = QuickLookupEngine(store, wmn_sites=[github], http_client=FakeHttp())

        job_id = engine.start("octocat")
        job = self._completed(store, job_id)

        assert job["summary"]["counts"]["found"] == 1
        assert job["results"][0]["evidence_url"] == "https://github.com/octocat"
        assert job["results"][0]["data"]["login"] == "octocat"

    def test_catalog_failure_is_a_failed_source_not_empty_coverage(self, tmp_path):
        from types import SimpleNamespace

        class FakeHttp:
            def request(self, method, url, **kwargs):
                assert "wmn-data.json" in url
                return SimpleNamespace(status_code=500, text="catalog unavailable")

        store = QuickLookupStore(tmp_path / "engine-catalog.sqlite3")
        engine = QuickLookupEngine(store, http_client=FakeHttp())

        job_id = engine.start("octocat")
        job = self._completed(store, job_id)

        assert job["summary"]["counts"]["failed"] == 1
        assert job["results"][0]["source"] == "WhatsMyName Catalog"
        assert job["results"][0]["status"] == "failed"

    def test_mixed_source_outcomes_preserve_partial_coverage(self, tmp_path):
        from types import SimpleNamespace

        sites = [
            {
                "name": "GitHub (User)",
                "uri_check": "https://api.github.com/users/{account}",
                "uri_pretty": "https://github.com/{account}",
                "e_code": 200,
                "e_string": '"id":',
                "m_code": 404,
                "m_string": '"status": "404"',
            },
            {
                "name": "Reddit",
                "uri_check": "https://www.reddit.com/user/{account}/",
                "e_code": 200,
                "e_string": 'aria-label="Profile information',
                "m_code": 200,
                "m_string": "nobody on Reddit",
            },
            {
                "name": "Gravatar",
                "uri_check": "https://en.gravatar.com/{account}.json",
                "e_code": 200,
                "e_string": '{"entry":',
                "m_code": 404,
                "m_string": "User not found",
            },
            {
                "name": "Docker Hub (User)",
                "uri_check": "https://hub.docker.com/v2/users/{account}/",
                "e_code": 200,
                "e_string": '"uuid":',
                "m_code": 404,
                "m_string": "User not found",
            },
        ]

        class FakeHttp:
            def request(self, method, url, **kwargs):
                if "github.com" in url:
                    return SimpleNamespace(status_code=200, text='{"id": 1}')
                if "reddit.com" in url:
                    return SimpleNamespace(status_code=200, text="Just a moment... verify you are human")
                if "gravatar.com" in url:
                    return SimpleNamespace(status_code=404, text="User not found")
                return SimpleNamespace(status_code=500, text="upstream error")

        store = QuickLookupStore(tmp_path / "engine-mixed.sqlite3")
        engine = QuickLookupEngine(store, wmn_sites=sites, http_client=FakeHttp())

        job = self._completed(store, engine.start("octocat"))

        assert job["summary"]["counts"] == {
            "found": 1,
            "not_found": 1,
            "failed": 1,
            "blocked": 1,
            "not_checked": 0,
            "pending": 0,
        }
        assert job["summary"]["coverage_complete"] is False

    def test_catalog_failure_is_retried_on_the_next_submission(self, tmp_path):
        from types import SimpleNamespace

        github = {
            "name": "GitHub (User)",
            "uri_check": "https://api.github.com/users/{account}",
            "uri_pretty": "https://github.com/{account}",
            "e_code": 200,
            "e_string": '"id":',
            "m_code": 404,
            "m_string": '"status": "404"',
        }

        class FakeHttp:
            def __init__(self):
                self.catalog_calls = 0

            def request(self, method, url, **kwargs):
                if "wmn-data.json" in url:
                    self.catalog_calls += 1
                    if self.catalog_calls == 1:
                        return SimpleNamespace(status_code=500, text="catalog unavailable")
                    return SimpleNamespace(status_code=200, text=__import__("json").dumps({"sites": [github]}))
                return SimpleNamespace(status_code=200, text='{"id": 1, "login": "octocat"}')

        store = QuickLookupStore(tmp_path / "engine-retry.sqlite3")
        http = FakeHttp()
        engine = QuickLookupEngine(store, http_client=http)

        first = self._completed(store, engine.start("octocat"))
        second = self._completed(store, engine.start("octocat"))

        assert first["summary"]["counts"]["failed"] == 1
        assert second["summary"]["counts"]["found"] == 1
        assert http.catalog_calls == 2

    def test_catalog_json_with_challenge_words_is_not_misclassified(self, tmp_path):
        from types import SimpleNamespace

        github = {
            "name": "GitHub (User)",
            "uri_check": "https://api.github.com/users/{account}",
            "uri_pretty": "https://github.com/{account}",
            "e_code": 200,
            "e_string": '"id":',
            "m_code": 404,
            "m_string": '"status": "404"',
        }

        class FakeHttp:
            def request(self, method, url, **kwargs):
                if "wmn-data.json" in url:
                    text = __import__("json").dumps({"sites": [github], "note": "captcha and anti-bot"})
                    return SimpleNamespace(status_code=200, text=text)
                return SimpleNamespace(status_code=200, text='{"id": 1, "login": "octocat"}')

        store = QuickLookupStore(tmp_path / "engine-catalog-words.sqlite3")
        engine = QuickLookupEngine(store, http_client=FakeHttp())

        job = self._completed(store, engine.start("octocat"))

        assert job["summary"]["counts"]["found"] == 1
        assert job["results"][0]["source"] == "GitHub (User)"
