import json
import os
import tempfile
import time

import cherrypy
from cherrypy.test import helper

from sfwebui import SpiderFootWebUi
from spiderfoot import SpiderFootHelpers
from spiderfoot.quicklookup import QuickLookupEngine, QuickLookupStore


class TestQuickLookupWebRoutes(helper.CPWebCase):
    @staticmethod
    def setup_server():
        default_config = {
            '_debug': False,
            '__logging': True,
            '__outputfilter': None,
            '_useragent': 'SpiderFoot QuickLookup Tests',
            '_dnsserver': '',
            '_fetchtimeout': 5,
            '_internettlds': 'https://publicsuffix.org/list/effective_tld_names.dat',
            '_internettlds_cache': 72,
            '_genericusers': '',
            '__database': f"{SpiderFootHelpers.dataPath()}/spiderfoot.test.db",
            '__modules__': {},
            '__correlationrules__': None,
            '_socks1type': '',
            '_socks2addr': '',
            '_socks3port': '',
            '_socks4user': '',
            '_socks5pwd': '',
            '__logstdout': False,
        }
        app = SpiderFootWebUi({'root': '/'}, default_config)
        database = os.path.join(tempfile.mkdtemp(prefix="quicklookup-web-"), "lookup.sqlite3")
        app.quicklookup_service = QuickLookupEngine(QuickLookupStore(database), wmn_sites=[])
        conf = {
            '/static': {
                'tools.staticdir.on': True,
                'tools.staticdir.dir': 'static',
                'tools.staticdir.root': f"{os.path.dirname(os.path.abspath(__file__))}/../../spiderfoot",
            }
        }
        cherrypy.tree.mount(app, script_name='/', config=conf)

    def test_quicklookup_page_and_assets_are_available(self):
        self.getPage('/quicklookup')
        self.assertStatus('200 OK')
        self.assertInBody('id="quick-lookup-form"')
        self.assertInBody('Source coverage')
        self.assertInBody('placeholder="Username, email, or domain"')
        self.getPage('/static/css/quicklookup.css')
        self.assertStatus('200 OK')
        self.getPage('/static/js/quicklookup.js')
        self.assertStatus('200 OK')

    def test_source_latency_units_stay_attached(self):
        self.getPage('/static/js/quicklookup.js')
        self.assertStatus('200 OK')
        self.assertInBody('\\u00a0ms')

    def test_client_distinguishes_partial_coverage_from_complete(self):
        self.getPage('/static/js/quicklookup.js')
        self.assertStatus('200 OK')
        self.assertInBody("'Partial'")
        self.assertInBody('coverage-incomplete')

    def test_mobile_filter_buttons_have_accessible_touch_targets(self):
        self.getPage('/static/css/quicklookup.css')
        self.assertStatus('200 OK')
        self.assertInBody('.filters button { min-height: 44px;')

    def test_client_progress_tracks_definitive_coverage(self):
        self.getPage('/static/js/quicklookup.js')
        self.assertStatus('200 OK')
        self.assertInBody('job.summary.checked')

    def test_current_lookup_scrolls_to_coverage_on_mobile(self):
        self.getPage('/static/js/quicklookup.js')
        self.assertStatus('200 OK')
        self.assertInBody("block: 'start'")
        self.assertNotInBody("block: 'nearest'")
        self.assertInBody('renderResults(job.results);\n      revealJobAfterLayout();')

    def test_client_ignores_stale_job_responses(self):
        self.getPage('/quicklookup')
        self.assertStatus('200 OK')
        self.assertInBody('/static/js/quicklookup-gate.js')
        self.getPage('/static/js/quicklookup-gate.js')
        self.assertStatus('200 OK')
        self.getPage('/static/js/quicklookup.js')
        self.assertStatus('200 OK')
        self.assertInBody('new QuickLookupRequestGate()')
        self.assertInBody('requestGate.begin(token)')
        self.assertInBody('requestGate.isCurrent(token)')
        self.assertInBody('requestGate.finish(token)')

    def test_existing_navigation_links_to_quicklookup(self):
        self.getPage('/newscan')
        self.assertStatus('200 OK')
        self.assertInBody('id="nav-link-quicklookup"')

    def test_invalid_target_returns_json_400(self):
        self.getPage('/quicklookupstart?target=John%20Smith')
        self.assertStatus('400 Bad Request')
        payload = json.loads(self.body.decode('utf-8'))
        self.assertIn('error', payload)

    def test_unknown_job_returns_json_404(self):
        self.getPage('/quicklookupstatus?id=unknown')
        self.assertStatus('404 Not Found')
        payload = json.loads(self.body.decode('utf-8'))
        self.assertIn('error', payload)

    def test_phone_start_status_and_history_round_trip(self):
        self.getPage(
            '/quicklookupstart',
            method='POST',
            body='target=%2B14155552671&mode=fast',
            headers=[
                ('Content-Type', 'application/x-www-form-urlencoded'),
                ('Content-Length', str(len('target=%2B14155552671&mode=fast'))),
            ],
        )
        self.assertStatus('200 OK')
        job_id = json.loads(self.body.decode('utf-8'))['id']

        for _ in range(100):
            self.getPage(f'/quicklookupstatus?id={job_id}')
            self.assertStatus('200 OK')
            job = json.loads(self.body.decode('utf-8'))
            if job['status'] == 'complete':
                break
            time.sleep(0.01)
        self.assertEqual(job['status'], 'complete')
        self.assertEqual(job['results'][0]['source'], 'Phone Validation')
        self.assertEqual(job['results'][0]['status'], 'found')
        self.assertTrue(job['summary']['coverage_complete'])

        self.getPage('/quicklookuphistory')
        self.assertStatus('200 OK')
        history = json.loads(self.body.decode('utf-8'))
        self.assertTrue(any(item['id'] == job_id for item in history))
