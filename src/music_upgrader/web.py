"""Authenticated, LAN HTTP prototype. Browser sessions have persisted absolute expiry."""
import hmac
import secrets
import time
from datetime import datetime, timezone
from functools import wraps
from contextlib import nullcontext
from flask import g, Flask, request, jsonify, make_response, render_template_string, render_template, redirect
from werkzeug.security import check_password_hash
from .adapters import metadata_action


def quality_summary(tracks, field):
    values = {(str(t.get(field, {}).get('codec') or 'unknown').upper(), t.get(field, {}).get('bits'),
               t.get(field, {}).get('sample_rate_hz'), t.get(field, {}).get('channels')) for t in tracks}
    if not values:
        return 'Quality unavailable'
    if len(values) != 1:
        return 'Mixed qualities — see tracks below'
    codec, bits, rate, channels = values.pop()
    resolution = f'{bits}-bit' if bits else 'unknown bit depth'
    sample_rate = f'{rate / 1000:g} kHz' if isinstance(rate, (int, float)) and rate else 'unknown sample rate'
    mode = 'stereo' if channels == 2 else ('mono' if channels == 1 else f'{channels or "unknown"} channels')
    return f'{codec} · {resolution} · {sample_rate} · {mode}'



def candidate_quality_summary(files):
    """Summarize major qualities for display without changing per-file evidence."""
    from .policy import LOSSY, LOSSLESS
    lossy, depths, unreported, other = set(), set(), set(), set()
    for file in files:
        codec = str(file.get('codec') or '').strip().lower()
        bits = file.get('bits')
        bits = bits if type(bits) is int and bits > 0 else None
        if codec in LOSSY:
            lossy.add(codec.upper())
        elif codec in LOSSLESS:
            if bits:
                depths.add(bits)
            else:
                unreported.add(codec.upper())
        else:
            known = [codec.upper()] if codec and codec != 'unknown' else []
            if bits:
                known.append(f'{bits}-bit')
            # A rate alone is still useful when no major category is available.
            rate = file.get('sample_rate_hz')
            if not known and type(rate) in (int, float) and rate > 0:
                known.append(f'{rate / 1000:g} kHz')
            other.add(' · '.join(known) or 'Unknown quality')
    categories = []
    if lossy:
        categories.append(' / '.join(sorted(lossy, key=lambda value: (value != 'MP3', value))) + ' Lossy')
    if depths:
        label = f'{min(depths)}-bit'
        if len(depths) > 1:
            label += f' – {max(depths)}-bit'
        categories.append(label + ' Lossless')
    summary = ' – '.join(categories)
    extra = []
    if unreported:
        extra.append('Lossless (bit depth varies or unreported)' if depths else ' / '.join(sorted(unreported)) + ' Lossless')
    extra.extend(sorted(other))
    return '; '.join(([summary] if summary else []) + extra) or 'Unknown quality'


def create_app(service, secret_key, admin_password_hash, cli_token, metadata=None, acquisition=None, imports=None, automation=None, password_store=None, settings_store=None, configuration=None):
    if not secret_key or not admin_password_hash or not cli_token:
        raise ValueError('Authentication secrets are required')
    from .settings import SettingsStore
    settings_store = settings_store or SettingsStore(service)
    app = Flask(__name__)
    app.add_template_filter(candidate_quality_summary, 'candidate_quality_summary')
    app.config.update(SECRET_KEY=secret_key, MAX_CONTENT_LENGTH=65536)
    from .planning import PlanningService, PlanningError
    from .adapters import AdapterError
    planning = PlanningService(service, metadata)
    if configuration is not None:
        configuration.register_planning(planning)
    from .acquisition import AcquisitionService
    acquisition = acquisition or AcquisitionService(service, planning)
    imports = imports or getattr(acquisition, "imports", None)

    @app.template_filter('utc_time')
    def utc_time(value):
        from .display_time import local_time
        return local_time(value)

    @app.template_filter('duration')
    def duration(value):
        if not isinstance(value, (int, float)):
            return 'Unknown'
        seconds = round(value / 1000)
        return f'{seconds // 60}:{seconds % 60:02d}'

    @app.template_filter('delta_seconds')
    def delta_seconds(value):
        return f'{value / 1000:+.1f} s' if isinstance(value, (int, float)) else 'Unknown'

    @app.template_filter('yes_no')
    def yes_no(value):
        return 'Yes' if value is True else 'No' if value is False else 'Unknown'

    from .authentication import SessionStore
    sessions, failures = SessionStore(service), {}

    def session():
        if hasattr(g, 'browser_session'):
            return g.browser_session
        token = request.cookies.get('mu_session', '')
        item = sessions.get(token)
        if item and item['expires'] > time.time():
            g.browser_session = item
            return item
        sessions.pop(token, None)
        return None

    def protected(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            bearer = request.headers.get('Authorization', '')
            authenticated = bearer.startswith('Bearer ') and hmac.compare_digest(bearer[7:], cli_token)
            item = session()
            if not authenticated and not item:
                return (jsonify(error='Authentication required'), 401) if request.path.startswith('/api/') else redirect('/login')
            if request.method == 'POST' and not authenticated:
                csrf = request.headers.get('X-CSRF-Token', '') or request.form.get('csrf', '')
                if not hmac.compare_digest(csrf, item['csrf']):
                    return jsonify(error='Invalid CSRF token'), 403
            gate = configuration.read() if configuration is not None and not (request.method == 'POST' and request.path.startswith('/settings/')) else nullcontext()
            with gate, metadata_action(interactive=True):
                return fn(*args, **kwargs)
        return wrapped

    @app.after_request
    def headers(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Content-Security-Policy'] = "default-src 'self'; frame-ancestors 'none'; form-action 'self'"
        return response

    @app.errorhandler(ValueError)
    def bad_request(error):
        message = 'Invalid request; check selection and workflow state'
        return (jsonify(error=message), 400) if request.path.startswith('/api/') else (page('base.html', error=message), 400)

    @app.errorhandler(PlanningError)
    @app.errorhandler(AdapterError)
    def planning_failure(error):
        from .planning import PlanningError
        from .adapters import AdapterError
        if isinstance(error, (PlanningError, AdapterError)):
            status = getattr(error, 'status_code', 503)
            extra_headers = {'Retry-After': str(error.retry_after)} if hasattr(error, 'retry_after') else {}
            if request.path.startswith('/api/'):
                return jsonify(error=str(error)), status, extra_headers
            from .adapters import MetadataRateLimited
            if isinstance(error, MetadataRateLimited) and request.method == 'GET' and request.endpoint in ('editions_page', 'preview_page'):
                return page('metadata-wait.html', retry_after=error.retry_after, plan_id=request.view_args['plan_id']), 200, extra_headers
            return page('base.html', error=str(error)), status, extra_headers
        from werkzeug.exceptions import HTTPException
        if isinstance(error, HTTPException): return error
        raise error

    @app.errorhandler(KeyError)
    def missing(error):
        return jsonify(error='Not found'), 404

    @app.get('/favicon.ico')
    def favicon():
        return app.send_static_file('favicon.svg')

    def login_failure(message, status, json_message=None):
        if request.accept_mimetypes.best_match(['application/json', 'text/html']) != 'text/html':
            return jsonify(error=json_message or message), status
        token = secrets.token_urlsafe(32)
        response = make_response(render_template('login.html', token=token, login_error=message), status)
        response.set_cookie('mu_login', token, httponly=True, samesite='Strict', max_age=600)
        return response

    @app.route('/login', methods=['GET', 'POST'])
    def login():
        if request.method == 'GET':
            token = secrets.token_urlsafe(32)
            response = make_response(render_template('login.html', token=token))
            response.set_cookie('mu_login', token, httponly=True, samesite='Strict', max_age=600)
            return response
        if not request.cookies.get('mu_login') or not hmac.compare_digest(request.cookies['mu_login'], request.form.get('csrf', '')):
            return login_failure('Your sign-in form expired. Please enter your password again.', 403, 'Invalid CSRF token')
        address = request.remote_addr or 'unknown'
        now = time.time()
        sessions.prune(now)
        for remote in list(failures):
            if failures[remote][1] <= now:
                failures.pop(remote, None)
        if len(sessions) >= 256 or (address not in failures and len(failures) >= 1024):
            return login_failure('Authentication capacity reached; try later', 429)
        count, until = failures.get(address, (0, now + 300))
        if until < now:
            count, until = 0, now + 300
        if count >= 5:
            return login_failure('Too many sign-in attempts. Please try again later.', 429, 'Try again later')
        if not check_password_hash(password_store.current_hash if password_store else admin_password_hash, request.form.get('password', '')):
            failures[address] = (count + 1, until)
            return login_failure('Invalid credentials', 401)
        failures.pop(address, None)
        token = secrets.token_urlsafe(32)
        duration = settings_store.login_duration()
        sessions[token] = {'csrf': secrets.token_urlsafe(32), 'expires': now + duration}
        response = redirect('/')
        response.set_cookie('mu_session', token, httponly=True, samesite='Strict', max_age=duration)
        response.delete_cookie('mu_login')
        return response

    @app.after_request
    def persist_browser_session(response):
        item = getattr(g, 'browser_session', None)
        if item is not None:
            sessions.save_existing(request.cookies.get('mu_session', ''), item)
        return response

    def page(template, **context):
        return render_template(template, csrf=(session() or {}).get('csrf', ''), available=planning.available, password_change_available=password_store is not None, **context)

    @app.route('/account/password', methods=['GET', 'POST'])
    @protected
    def account_password():
        if not session():
            return jsonify(error='Browser sign-in required'), 403
        if request.method == 'GET':
            return redirect('/settings#account')
        if password_store is None:
            return page('settings.html', **settings_context(password_error='Password changes are unavailable in this configuration.')), 503
        if request.method == 'POST':
            from .authentication import PasswordError
            csrf = request.headers.get('X-CSRF-Token', '') or request.form.get('csrf', '')
            if not hmac.compare_digest(csrf, session()['csrf']):
                return jsonify(error='Invalid CSRF token'), 403
            address = request.remote_addr or 'unknown'
            current_time = time.time()
            count, until = failures.get(address, (0, current_time + 300))
            if until <= current_time:
                count, until = 0, current_time + 300
            if count >= 5:
                return page('settings.html', **settings_context(password_error='Too many password attempts. Please try again later.')), 429
            current_password = request.form.get('current_password', '')
            if not check_password_hash(password_store.current_hash, current_password):
                failures[address] = (count + 1, until)
                return page('settings.html', **settings_context(password_error='Current password is incorrect')), 400
            try:
                password_store.change(request.form.get('current_password', ''), request.form.get('new_password', ''), request.form.get('confirm_password', ''))
            except PasswordError as error:
                return page('settings.html', **settings_context(password_error=str(error))), 400
            failures.pop(address, None)
            sessions.clear()
            response = redirect('/login?password_changed=1')
            response.delete_cookie('mu_session')
            return response
        return redirect('/settings#account')

    def settings_context(**extra):
        config = settings_store.config()
        return dict(discovery_settings=settings_store.discovery(),
                    connection_config={name: config.get(name, '') for name in ('lidarr_url', 'tidarr_url')},
                    lidarr_key_saved=bool(config.get('lidarr_api_key')),
                    tidarr_key_saved=bool(config.get('tidarr_api_key')),
                    connection_changes_available=configuration is not None,
                    login_duration=settings_store.login_duration(), **extra)

    @app.get('/settings')
    @protected
    def settings_page():
        if not session():
            return jsonify(error='Browser sign-in required'), 403
        return page('settings.html', **settings_context())

    @app.post('/settings/<section>')
    @protected
    def save_settings(section):
        if not session():
            return jsonify(error='Browser sign-in required'), 403
        csrf = request.headers.get('X-CSRF-Token', '') or request.form.get('csrf', '')
        if not hmac.compare_digest(csrf, session()['csrf']):
            return jsonify(error='Invalid CSRF token'), 403
        try:
            if section == 'discovery':
                settings_store.save_discovery({key: request.form.get(key, '') for key in
                    ('albums_per_batch', 'wait_min_minutes', 'wait_max_minutes',
                     'request_spacing_seconds', 'requests_per_batch', 'recheck_days')})
                message = 'Discovery settings saved. Changes apply to the next batch; saved waits and cooldowns remain in force.'
            elif section == 'session':
                settings_store.save_login_duration(request.form.get('login_duration', ''))
                message = 'Login duration saved. It applies the next time you sign in.'
            elif section in ('config', 'test-lidarr', 'test-tidarr'):
                if configuration is None:
                    return page('settings.html', **settings_context(settings_error='Connection changes are unavailable in this configuration.')), 503
                values = {key: request.form.get(key, '') for key in
                          ('lidarr_url', 'tidarr_url', 'lidarr_api_key', 'tidarr_api_key')}
                values['clear_tidarr_api_key'] = request.form.get('clear_tidarr_api_key') == 'on'
                if section == 'config':
                    configuration.save(values)
                    message = 'Connection configuration saved and applied.'
                else:
                    configuration.test(section.removeprefix('test-'), values)
                    message = 'Connection test succeeded. Configuration was not changed.'
            else:
                return jsonify(error='Unknown settings section'), 404
        except (ValueError, OSError):
            # Never echo provider errors, submitted credentials or URLs with credentials.
            return page('settings.html', **settings_context(settings_error='Could not save or test these settings. Check the values; connection changes require idle downloads and imports.')), 400
        return page('settings.html', **settings_context(settings_message=message))

    @app.get('/')
    @protected
    def index():
        return redirect('/library')

    def latest_attempts():
        latest = {}
        if not hasattr(planning, 'attempt_history'):
            return latest
        for attempt in planning.attempt_history():
            latest.setdefault(attempt['album_id'], attempt)
        return latest

    def automation_service():
        nonlocal automation
        if automation is None:
            from .discovery import AutomationService
            automation = AutomationService(planning)
        return automation

    def selected_scan(identifier=None):
        value = automation_service().scan(identifier) if identifier else automation_service().latest_scan()
        if identifier and not value:
            raise PlanningError('Candidate scan not found', 404)
        return value

    def candidate_filters():
        return {key: request.args.get(key, default) for key, default in
                [('quality','all'),('codec','all'),('bits','all'),('rate','all'),('sort','artist'),('direction','asc'),
                 ('check_status','all'),('checked','all'),('checked_from',''),('checked_to','')]} | {'local_dates': not request.path.startswith('/api/')}

    @app.get('/status')
    @protected
    def status_page():
        auto = automation_service()
        scan = auto.latest_scan()
        progress = scan['progress'] if scan else auto.inventory_status()
        items = [item for item in (scan or {}).get('items', []) if item['state'] != 'unavailable']
        coverage = dict(progress)
        coverage['successful'] = sum(bool(item.get('last_success_at')) and not item.get('error_at') for item in items)
        coverage['unchecked'] = progress.get('unchecked', sum(item.get('last_success_at') is None for item in items))
        policy = getattr(auto, 'policy', None)
        activity = policy.status_snapshot() if policy else {}
        from .status_metrics import StatusMetrics
        metrics = StatusMetrics(auto).snapshot(request.args.get('range', '24h'))
        sync = getattr(auto, 'lidarr_sync', None)
        lidarr = sync.status_snapshot() if sync else {}
        return page('status.html', coverage=coverage, activity=activity, metrics=metrics, lidarr=lidarr)

    @app.get('/candidates')
    @protected
    def candidates_page():
        scan = selected_scan(request.args.get('scan_id'))
        if scan:
            scan = automation_service().view_scan(scan['id'], **candidate_filters())
        return page('candidates.html', scan=scan, inventory_progress=scan['progress'] if scan else automation_service().inventory_status())

    @app.post('/candidates/scan')
    @protected
    def start_candidate_scan():
        scan = automation_service().start_scan(include_previous=request.form.get('include_previous') == 'on')
        return redirect('/candidates?scan_id=' + scan['id'])

    @app.post('/candidates/<scan_id>/resume')
    @protected
    def resume_candidate_scan(scan_id):
        selected_scan(scan_id)
        automation_service().resume_scan(scan_id)
        return redirect('/candidates?scan_id=' + scan_id)

    @app.post('/candidates/<scan_id>/retry')
    @protected
    def retry_candidates_form(scan_id):
        values = request.form.getlist('album_ids')
        if not all(value.isdecimal() for value in values):
            raise PlanningError('Invalid album selection')
        automation_service().retry_selected(scan_id, [int(value) for value in values])
        return redirect('/candidates?scan_id=' + scan_id)

    @app.post('/api/v1/candidates/scans/<scan_id>/retry')
    @protected
    def retry_candidates_api(scan_id):
        data = payload(['album_ids'])
        return jsonify(automation_service().retry_selected(scan_id, data.get('album_ids', [])))

    @app.post('/candidates/<scan_id>/plans')
    @protected
    def candidate_plan(scan_id):
        selected_scan(scan_id)
        plan = automation_service().create_candidate_plan(scan_id, [int(x) for x in request.form.getlist('album_ids')])
        return redirect('/plans/' + plan['id'])

    @app.route('/api/v1/candidates/scans', methods=['GET', 'POST'])
    @protected
    def candidate_scans_api():
        if request.method == 'GET':
            scan = selected_scan()
            return jsonify(automation_service().view_scan(scan['id'], **candidate_filters()) if scan else None)
        data = payload(['include_previous'])
        if type(data.get('include_previous', False)) is not bool:
            raise PlanningError('include_previous must be true or false')
        return jsonify(automation_service().start_scan(include_previous=data.get('include_previous', False))), 201

    @app.get('/api/v1/candidates/scans/<scan_id>')
    @protected
    def candidate_scan_api(scan_id):
        selected_scan(scan_id)
        return jsonify(automation_service().view_scan(scan_id, **candidate_filters()))

    @app.post('/api/v1/candidates/scans/<scan_id>/resume')
    @protected
    def candidate_resume_api(scan_id):
        payload([])
        selected_scan(scan_id)
        return jsonify(automation_service().resume_scan(scan_id))

    @app.post('/api/v1/candidates/scans/<scan_id>/plans')
    @protected
    def candidate_plan_api(scan_id):
        data = payload(['album_ids'])
        selected_scan(scan_id)
        return jsonify(automation_service().create_candidate_plan(scan_id, data.get('album_ids', []))), 201

    @app.get('/library')
    @protected
    def library_page():
        edit_plan = planning.plan(request.args['plan_id']) if request.args.get('plan_id') else None
        draft_id = None if edit_plan else request.args.get('draft_id') or (session() or {}).get('draft_id')
        draft = planning.draft(draft_id) if draft_id else None
        if draft and (draft.get('abandoned_at') or draft.get('created_run_id')):
            draft = None
        artist_id = request.args.get('artist_id', type=int)
        refresh = request.args.get('refresh') == 'true'
        artists = planning.artists(request.args.get('query', ''), refresh=refresh) if planning.available else []
        albums = planning.albums(artist_id, request.args.get('album_query', ''), refresh=refresh) if artist_id else []
        artists = sorted(artists, key=lambda artist: ((artist.get('name') or '').casefold(), artist['id']))
        def album_order(album):
            year = (album.get('release_date') or '')[:4]
            return (int(year) if year.isdecimal() and int(year) > 0 else 10000,
                    (album.get('title') or '').casefold(), album['id'])
        albums = sorted(albums, key=album_order)
        if request.args.get('show_missing') != 'true':
            albums = [album for album in albums if album.get('has_files', bool(album.get('file_count')))]
        number = max(1, request.args.get('page', 1, type=int))
        total = len(albums)
        visible = [dict(album) for album in albums[(number-1)*25:number*25]]
        source = planning.metadata
        qualities = source.library_qualities(artist_id, refresh=refresh) if artist_id and hasattr(source, 'library_qualities') else {}
        for album in visible:
            album['existing_quality'] = quality_summary([{'file': f} for f in qualities.get(album['id'], [])], 'file').replace(' — see tracks below', '')
        return page('library.html', artists=artists, albums=visible, draft=draft, edit_plan=edit_plan, artist_id=artist_id, number=number, total=total, previous_attempts=latest_attempts())

    @app.post('/selection')
    @protected
    def new_selection():
        draft = planning.new_draft()
        if request.form.getlist('add_ids'):
            draft = planning.update_draft(draft['id'], draft['revision'], add_ids=[int(x) for x in request.form.getlist('add_ids')])
        if session(): session()['draft_id'] = draft['id']
        from urllib.parse import urlencode
        return redirect('/library?' + urlencode({'draft_id': draft['id'], **({'artist_id': request.form['artist_id']} if request.form.get('artist_id') else {})}))

    @app.route('/selection/<draft_id>', methods=['GET', 'POST'])
    @protected
    def selection_page(draft_id):
        if request.method == 'POST':
            planning.update_draft(draft_id, int(request.form['revision']),
                add_ids=[int(x) for x in request.form.getlist('add_ids')],
                remove_ids=[int(x) for x in request.form.getlist('remove_ids')],
                test_run=request.form.get('test_run') == 'on' if 'set_test_run' in request.form else None)
            if request.form.get('return_library'):
                from urllib.parse import urlencode
                return redirect('/library?' + urlencode({'draft_id': draft_id, 'artist_id': request.form.get('artist_id', '')}))
            return redirect('/selection/' + draft_id)
        return page('selection.html', draft=planning.draft(draft_id))

    @app.post('/selection/<draft_id>/finalize')
    @protected
    def finalize_selection(draft_id):
        plan = planning.finalize_draft(draft_id, int(request.form['revision']), request.form.get('idempotency_key'))
        if session(): session().pop('draft_id', None)
        return redirect('/plans/' + plan['id'])

    @app.get('/plans')
    @protected
    def plans_page():
        if request.args.get('view') == 'history':
            return redirect('/history')
        plans = [plan for plan in planning.list_plans() if plan.get('lifecycle', 'active') == 'active']
        return page('plans.html', plans=plans, drafts=planning.list_drafts())

    @app.get('/plans/<plan_id>')
    @protected
    def plan_page(plan_id):
        downloads = acquisition.status(plan_id)
        for job in downloads['jobs']:
            tracks = (job.get('report') or {}).get('tracks', [])
            job['existing_quality'] = quality_summary(tracks, 'baseline')
            job['downloaded_quality'] = quality_summary(tracks, 'delivered')
            job['imports_available'] = imports is not None
        downloads['imports_active'] = any((job.get('decision') or {}).get('state') in ('pending', 'importing') for job in downloads['jobs'])
        plan = planning.plan(plan_id)
        for album in plan['albums']:
            library = (album.get('confirmation') or album.get('match') or {}).get('library', {})
            album['existing_quality'] = quality_summary([{'file': f} for f in library.get('files', [])], 'file').replace(' — see tracks below', '')
        latest = {job['album_id']: job for job in downloads['jobs']}
        downloads['unstarted_albums'] = [album for album in plan['albums'] if album['album_id'] not in latest]
        for album in plan['albums']:
            job = latest.get(album['album_id'])
            decision = (job or {}).get('decision') or {}
            if decision:
                album['progress_label'] = {'imported': 'Imported', 'importing': 'Importing…', 'pending': 'Import submitted',
                    'rejected': 'Rejected', 'unknown': 'Import needs review', 'failed': 'Import failed'}.get(decision.get('state'), 'Decision recorded')
            elif job and job['state'] == 'complete':
                album['progress_label'] = 'Awaiting import decision' if (job.get('report') or {}).get('outcome') == 'eligible' else 'Verification needs review'
            elif job:
                album['progress_label'] = job['state'].replace('_', ' ').title()
        if 'summary' not in downloads:
            # Also support existing integrations supplying their own status view.
            downloads['summary'] = {'total': len(plan['albums']), 'verified': sum(job['state'] == 'complete' for job in latest.values()),
                'ready': sum(a['state'] == 'confirmed' and not a.get('confirmation_stale') for a in downloads['unstarted_albums']),
                'matching': sum(not a.get('confirmation') and (a.get('match') or {}).get('state') == 'pending' for a in downloads['unstarted_albums']),
                'needs_choice': 0}
        return page('plan.html', plan=plan, downloads=downloads, download_key=secrets.token_urlsafe(24))

    @app.route('/plans/<plan_id>/edit', methods=['GET', 'POST'])
    @protected
    def edit_plan_page(plan_id):
        plan = planning.plan(plan_id)
        if request.method == 'POST':
            planning.edit_plan(plan_id, int(request.form['revision']),
                title=request.form.get('title', plan.get('title_override', '')),
                add_ids=[int(x) for x in request.form.getlist('add_ids')],
                remove_ids=[int(x) for x in request.form.getlist('remove_ids')],
                test_run=request.form.get('test_run') == 'on' if 'set_test_run' in request.form else None)
            if request.form.get('return_library'):
                from urllib.parse import urlencode
                return redirect('/library?' + urlencode({'plan_id': plan_id, 'artist_id': request.form.get('artist_id', '')}))
            return redirect('/plans/' + plan_id)
        return page('plan-edit.html', plan=plan)

    @app.post('/plans/<plan_id>/<action>')
    @protected
    def plan_lifecycle_form(plan_id, action):
        planning.set_lifecycle(plan_id, action)
        return redirect('/plans')

    @app.post('/selection/<draft_id>/abandon')
    @protected
    def abandon_selection_form(draft_id):
        planning.abandon_draft(draft_id)
        if session() and session().get('draft_id') == draft_id:
            session().pop('draft_id', None)
        return redirect('/plans')

    def import_action(plan_id, job_id, action, reason='', mapping=None, review_token=None):
        if imports is None:
            raise PlanningError('Import actions are not configured', 503)
        with service.connect() as db:
            job = db.execute('SELECT run_id FROM download_jobs WHERE id=?', (job_id,)).fetchone()
        if not job or job['run_id'] != plan_id:
            raise PlanningError('Download does not belong to this plan', 404)
        if action not in ('accept', 'reject', 'cleanup', 'status', 'review', 'accept-reviewed'):
            raise PlanningError('Unknown import action', 404)
        if action == 'accept-reviewed':
            if mapping is None:
                raise PlanningError('Reviewed mapping is required')
            return imports.accept(job_id, mapping=mapping, review_token=review_token)
        if action == 'reject':
            return imports.reject(job_id, reason)
        return getattr(imports, action)(job_id)

    @app.get('/plans/<plan_id>/downloads/<job_id>/review')
    @protected
    def import_review_page(plan_id, job_id):
        return page('import-review.html', review=import_action(plan_id, job_id, 'review'))

    @app.post('/plans/<plan_id>/downloads/<job_id>/<action>')
    @protected
    def import_form(plan_id, job_id, action):
        from .imports import ImportReviewRequired
        mapping = None
        if action == 'accept-reviewed':
            paths, ids = request.form.getlist('path'), request.form.getlist('track_id')
            if len(paths) != len(ids) or not all(value.isdecimal() for value in ids):
                return page('import-review.html', review=import_action(plan_id, job_id, 'review'), review_error='Choose a library track for every staged file.'), 400
            mapping = [dict(path=path, track_id=int(identifier)) for path, identifier in zip(paths, ids)]
        try:
            import_action(plan_id, job_id, action, request.form.get('reason', ''), mapping, request.form.get('review_token'))
        except ImportReviewRequired:
            return redirect('/plans/' + plan_id + '/downloads/' + job_id + '/review')
        except PlanningError as error:
            if action != 'accept-reviewed':
                raise
            return page('import-review.html', review=import_action(plan_id, job_id, 'review'), review_error=str(error)), error.status_code
        return redirect('/plans/' + plan_id)

    @app.route('/api/v1/plans/<plan_id>/downloads/<job_id>/<action>', methods=['GET', 'POST'])
    @protected
    def import_api(plan_id, job_id, action):
        from .imports import ImportReviewRequired
        if request.method == 'GET':
            if action not in ('status', 'review'):
                raise PlanningError('Use POST for import decisions', 405)
            return jsonify(import_action(plan_id, job_id, action))
        data = payload(['reason', 'mapping', 'review_token'])
        try:
            return jsonify(import_action(plan_id, job_id, action, data.get('reason', ''), data.get('mapping'), data.get('review_token')))
        except ImportReviewRequired as error:
            return jsonify(error=str(error), review_url='/api/v1/plans/' + plan_id + '/downloads/' + job_id + '/review'), 409

    @app.route('/plans/<plan_id>/albums/<int:album_id>/tidal-request', methods=['GET', 'POST'])
    @protected
    def tidal_request_page(plan_id, album_id):
        from urllib.parse import urlencode
        from itsdangerous import URLSafeTimedSerializer, BadSignature
        signer = URLSafeTimedSerializer(app.secret_key, salt='tidal-request')
        prepared_token = None
        confirming = request.method == 'POST' and request.form.get('action') == 'confirm'
        preview = None if confirming else planning.tidal_request_preview(plan_id, album_id)
        fields = preview['fields'] if preview else {}
        form_url = None
        if request.method == 'POST':
            fields = {key: request.form.get(key, '').strip() for key in ('artist', 'album', 'country', 'label', 'year', 'distributor')}
            if any(len(value) > 500 for value in fields.values()):
                raise PlanningError('Request fields must be at most 500 characters')
            if request.form.get('action') == 'confirm':
                try:
                    prepared = signer.loads(request.form.get('prepared_token', ''), max_age=86400)
                except BadSignature:
                    raise PlanningError('Prepared request expired or changed. Prepare it again.')
                if prepared['plan_id'] != plan_id or prepared['album_id'] != album_id:
                    raise PlanningError('Prepared request belongs to another album')
                planning.confirm_tidal_request(plan_id, album_id, prepared['fields'], source=prepared['source'])
                return redirect('/plans/' + plan_id)
            labels = {'country': 'Where do you live (country)?', 'artist': 'Who is the artist?',
                      'album': 'What is the album or track name?', 'label': 'Do you happen to know who is record label is?',
                      'year': '...or the release year?', 'distributor': '...or the distributor?'}
            values = {'prefill_' + labels[key]: value for key, value in fields.items() if value}
            values['prefill_What sort of content is missing?'] = 'Album'
            prepared_token = signer.dumps(dict(plan_id=plan_id, album_id=album_id, fields=fields, source=preview['source']))
            form_url = 'https://airtable.com/appB0CX2YVdBq18jB/shrCdaNj2xRMOVROe?' + urlencode(values)
        return page('tidal-request.html', plan=planning.plan(plan_id), album_id=album_id,
                    fields=fields, form_url=form_url, prepared_token=prepared_token)

    @app.get('/plans/<plan_id>/albums/<int:album_id>/editions')
    @protected
    def editions_page(plan_id, album_id):
        results = planning.search_editions(plan_id, album_id, request.args.get('query'), request.args.get('offset', 0, type=int), request.args.get('refresh') == 'true')
        return page('edition-search.html', plan=planning.plan(plan_id), album_id=album_id, results=results, previous_attempts=latest_attempts())

    @app.get('/plans/<plan_id>/albums/<int:album_id>/editions/<int:tidal_id>')
    @protected
    def preview_page(plan_id, album_id, tidal_id):
        preview = planning.preview_edition(plan_id, album_id, tidal_id, request.args.get('refresh') == 'true')
        return page('edition-review.html', plan=planning.plan(plan_id), album_id=album_id, preview=preview, key=secrets.token_urlsafe(24))

    @app.post('/plans/<plan_id>/albums/<int:album_id>/confirm')
    @protected
    def confirm_page(plan_id, album_id):
        result = planning.confirm_edition(plan_id, album_id, request.form['snapshot_id'], int(request.form['revision']), request.form['intent'], request.form.get('reason', ''), request.form.get('decision', 'confirmed'), request.form.get('idempotency_key'))
        next_album = next((a for a in result['albums'] if a['state'] == 'awaiting_confirmation'), None)
        if next_album:
            return redirect(f"/plans/{plan_id}/albums/{next_album['album_id']}/editions")
        return redirect('/plans/' + plan_id)

    @app.get('/history')
    @protected
    def history_page():
        return page('history.html', attempts=planning.visible_history() if hasattr(planning, 'visible_history') else [])

    @app.post('/history/<history_id>/delete')
    @protected
    def delete_history_row(history_id):
        planning.delete_history(history_id)
        return redirect('/history')

    @app.post('/actions/create')
    @protected
    def create_form():
        service.create_run([int(value.strip()) for value in request.form['album_ids'].split(',')], 'test_run' in request.form)
        return redirect('/')

    @app.post('/actions/confirm')
    @protected
    def confirm_form():
        import json
        service.confirm_edition(request.form['run_id'], int(request.form['album_id']), json.loads(request.form['candidate']))
        return redirect('/')

    @app.post('/actions/execute')
    @protected
    def execute_form():
        service.execute_next(request.form['run_id'])
        return redirect('/')

    @app.post('/actions/pause')
    @protected
    def pause_form():
        service.pause(request.form['run_id'])
        return redirect('/')

    @app.post('/logout')
    @protected
    def logout():
        sessions.pop(request.cookies.get('mu_session', ''), None)
        response = redirect('/login')
        response.delete_cookie('mu_session')
        return response

    @app.get('/api/v1/session')
    @protected
    def csrf():
        item = session()
        return jsonify(csrf=item['csrf'] if item else None)

    @app.route('/api/v1/runs', methods=['GET', 'POST'])
    @protected
    def runs():
        if request.method == 'GET':
            return jsonify(service.list_runs())
        data = request.get_json()
        if not isinstance(data, dict):
            raise ValueError('JSON object required')
        options = {}
        if request.headers.get('Idempotency-Key'):
            options['idempotency_key'] = request.headers['Idempotency-Key']
        return jsonify(service.create_run(data.get('album_ids', []), data.get('test_run', False), **options)), 201

    @app.get('/api/v1/runs/<run_id>')
    @protected
    def run(run_id):
        return jsonify(service.get_run(run_id))

    @app.post('/api/v1/runs/<run_id>/albums/<int:album_id>/confirm')
    @protected
    def confirm(run_id, album_id):
        return jsonify(service.confirm_edition(run_id, album_id, request.get_json()))

    @app.post('/api/v1/runs/<run_id>/execute-next')
    @protected
    def execute(run_id):
        return jsonify(service.execute_next(run_id))

    @app.post('/api/v1/runs/<run_id>/pause')
    @protected
    def pause(run_id):
        return jsonify(service.pause(run_id))

    def payload(allowed):
        data = request.get_json()
        if not isinstance(data, dict) or set(data) - set(allowed):
            raise ValueError('Invalid request fields')
        return data

    @app.get('/api/v1/library/artists')
    @protected
    def api_artists():
        return jsonify(planning.artists(request.args.get('query', ''), request.args.get('refresh') == 'true'))

    @app.get('/api/v1/library/albums')
    @protected
    def api_albums():
        return jsonify(planning.albums(request.args.get('artist_id', type=int), request.args.get('query', ''), request.args.get('refresh') == 'true'))

    @app.route('/api/v1/selection-drafts', methods=['GET', 'POST'])
    @protected
    def api_drafts():
        if request.method == 'GET':
            return jsonify(planning.list_drafts())
        payload([])
        return jsonify(planning.new_draft()), 201

    @app.route('/api/v1/selection-drafts/<draft_id>', methods=['GET', 'POST'])
    @protected
    def api_draft(draft_id):
        if request.method == 'GET': return jsonify(planning.draft(draft_id))
        data = payload(['revision', 'add_ids', 'remove_ids', 'test_run'])
        return jsonify(planning.update_draft(draft_id, data.get('revision'), data.get('add_ids'), data.get('remove_ids'), data.get('test_run')))

    @app.post('/api/v1/selection-drafts/<draft_id>/finalize')
    @protected
    def api_finalize(draft_id):
        data = payload(['revision'])
        return jsonify(planning.finalize_draft(draft_id, data.get('revision'), request.headers.get('Idempotency-Key')))

    @app.route('/api/v1/plans', methods=['GET', 'POST'])
    @protected
    def api_plans():
        if request.method == 'GET': return jsonify(planning.list_plans())
        data = payload(['album_ids', 'test_run'])
        return jsonify(planning.create_plan(data.get('album_ids'), data.get('test_run', False), request.headers.get('Idempotency-Key'))), 201

    @app.get('/api/v1/plans/<plan_id>')
    @protected
    def api_plan(plan_id):
        return jsonify(planning.plan(plan_id))

    @app.post('/api/v1/plans/<plan_id>/edit')
    @protected
    def api_edit_plan(plan_id):
        data = payload(['revision', 'title', 'add_ids', 'remove_ids', 'test_run'])
        current = planning.plan(plan_id)
        return jsonify(planning.edit_plan(plan_id, data.get('revision'), data.get('title', current.get('title_override', '')),
            data.get('add_ids'), data.get('remove_ids'), data.get('test_run')))

    @app.post('/api/v1/plans/<plan_id>/<action>')
    @protected
    def api_plan_lifecycle(plan_id, action):
        payload([])
        return jsonify(planning.set_lifecycle(plan_id, action))

    @app.post('/api/v1/selection-drafts/<draft_id>/abandon')
    @protected
    def api_abandon_selection(draft_id):
        payload([])
        planning.abandon_draft(draft_id)
        return jsonify(planning.draft(draft_id))

    @app.get('/api/v1/plans/<plan_id>/albums/<int:album_id>/editions')
    @protected
    def api_editions(plan_id, album_id):
        return jsonify(planning.search_editions(plan_id, album_id, request.args.get('query'), request.args.get('offset', 0, type=int), request.args.get('refresh') == 'true'))

    @app.get('/api/v1/plans/<plan_id>/albums/<int:album_id>/editions/<int:tidal_id>')
    @protected
    def api_preview(plan_id, album_id, tidal_id):
        return jsonify(planning.preview_edition(plan_id, album_id, tidal_id, request.args.get('refresh') == 'true'))

    @app.post('/api/v1/plans/<plan_id>/albums/<int:album_id>/confirm')
    @protected
    def api_confirm(plan_id, album_id):
        data = payload(['snapshot_id', 'revision', 'intent', 'reason', 'decision'])
        return jsonify(planning.confirm_edition(plan_id, album_id, data.get('snapshot_id'), data.get('revision'), data.get('intent'), data.get('reason', ''), data.get('decision', 'confirmed'), request.headers.get('Idempotency-Key')))

    @app.get('/api/v1/plans/<plan_id>/downloads')
    @protected
    def downloads_status(plan_id):
        return jsonify(acquisition.status(plan_id))

    @app.post('/api/v1/plans/<plan_id>/downloads/<action>')
    @protected
    def downloads_action(plan_id, action):
        data = payload(['retry_rejected'] if action == 'start' else [])
        if action == 'start':
            return jsonify(acquisition.start(plan_id, idempotency_key=request.headers.get('Idempotency-Key'), retry_rejected=data.get('retry_rejected', False)))
        if action not in ('pause', 'resume', 'reconcile'):
            return jsonify(error='Not found'), 404
        return jsonify(getattr(acquisition, action)(plan_id))

    @app.post('/plans/<plan_id>/downloads/<action>')
    @protected
    def downloads_form(plan_id, action):
        if action == 'start':
            acquisition.start(plan_id, idempotency_key=request.form.get('idempotency_key'), retry_rejected=request.form.get('retry_rejected') == 'on')
        elif action in ('pause', 'resume', 'reconcile'):
            getattr(acquisition, action)(plan_id)
        else:
            return jsonify(error='Not found'), 404
        return redirect('/plans/' + plan_id)

    return app
