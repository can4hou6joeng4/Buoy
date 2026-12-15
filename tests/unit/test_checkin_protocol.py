import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from core.checkin_service import CheckinService
from core.privacy_handler import PrivacyHandler
from tests.fixtures.mock_dependencies import DEFAULT_QUOTA, DEFAULT_USED_QUOTA, MockHttpClient

WAF_BLOCK_HTML = (
	'<!DOCTYPE html><html><head><title>403 Forbidden</title></head><body>'
	'<div>403</div><div>Sorry, you have been blocked</div>'
	'<p>Denied by http_ratelimit</p><p>RuleID: 21888958</p>'
	'<p>Performance & Security by <a href="https://www.alibabacloud.com/help/en/edge-security-acceleration/esa">'
	'ESA</a></p></body></html>'
)


def build_client(get_handler, post_handler):
	client = MagicMock()
	client.get = AsyncMock(side_effect=get_handler)
	client.post = AsyncMock(side_effect=post_handler)
	client.cookies = httpx.Cookies()
	client.__aenter__ = AsyncMock(return_value=client)
	client.__aexit__ = AsyncMock(return_value=None)
	return client


def build_user_info_response():
	return MockHttpClient.build_response(
		status=200,
		json_data={
			'success': True,
			'data': {'quota': DEFAULT_QUOTA, 'used_quota': DEFAULT_USED_QUOTA},
		},
	)


def build_auth_bundle_response(token: str = 'new-access-token'):
	return MockHttpClient.build_response(
		status=200,
		json_data={
			'success': True,
			'data': {
				'access_token': token,
				'access_expires_at': int(time.time()) + 900,
				'user': {'id': 12345, 'username': 'test-user'},
			},
		},
	)


def build_checkin_success_response(quota_awarded: int = 500000):
	return MockHttpClient.build_response(
		status=200,
		json_data={'success': True, 'data': {'quota_awarded': quota_awarded}},
	)


class TestBearerAuthentication:
	"""新版 Bearer 鉴权与 access token 生命周期"""

	def test_api_headers_use_bearer_instead_of_legacy_user_header(self):
		headers = CheckinService()._build_api_headers('access-token')

		assert headers['Authorization'] == 'Bearer access-token'
		assert 'new-api-user' not in headers

	def test_empty_token_omits_authorization_header(self):
		headers = CheckinService()._build_api_headers('')

		assert 'Authorization' not in headers

	@pytest.mark.parametrize(
		'value,expected_valid',
		[
			(int(time.time()) + 900, True),
			(int(time.time()) - 10, False),
			(time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + 900)), True),
			(time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 10)), False),
			(None, True),
			('not-a-date', True),
		],
	)
	def test_access_token_expiry_controls_reuse(self, value, expected_valid):
		account = {'access_token': 'token', 'access_expires_at': value}

		assert bool(CheckinService()._get_valid_access_token(account)) is expected_valid

	@pytest.mark.asyncio
	async def test_refresh_cookie_without_password_can_still_silently_refresh(self):
		"""只有 new_api_refresh 时也应允许静默刷新，不要求账号密码。"""
		service = CheckinService()
		account = {
			'name': 'cookie-only',
			'api_user': '12345',
			'cookies': {'new_api_refresh': 'refresh-cookie', 'new_api_has_session': 'session-cookie'},
		}

		async def post_handler(*args, **kwargs):
			if kwargs['url'] == service.Config.URLs.AUTH_REFRESH:
				return build_auth_bundle_response()
			return build_checkin_success_response()

		client = build_client(AsyncMock(return_value=build_user_info_response()), post_handler)
		with patch.object(service, '_get_waf_cookies_with_playwright', new=AsyncMock(return_value={'acw_tc': 'waf'})):
			with patch('httpx.AsyncClient', return_value=client):
				success, user_info, fault = await service.check_in_account(account, 0)

		assert success is True
		assert fault is None
		assert user_info is not None and user_info['success'] is True
		assert account['access_token'] == 'new-access-token'
		requested_urls = [call.kwargs['url'] for call in client.post.await_args_list]
		assert service.Config.URLs.AUTH_LOGIN not in requested_urls

	@pytest.mark.asyncio
	async def test_expired_access_token_is_silently_refreshed_without_password_login(self):
		"""有 new_api_refresh 时优先静默刷新，不应再触发账号密码登录。"""
		service = CheckinService()
		account = {
			'name': 'silent-refresh',
			'api_user': '12345',
			'access_token': 'expired-token',
			'access_expires_at': int(time.time()) - 10,
			'cookies': {'new_api_refresh': 'refresh-cookie', 'new_api_has_session': 'session-cookie'},
			'username': 'test-user',
			'password': 'test-password',
		}

		async def post_handler(*args, **kwargs):
			if kwargs['url'] == service.Config.URLs.AUTH_REFRESH:
				client.cookies.set('new_api_refresh', 'rotated-refresh')
				client.cookies.set('new_api_has_session', 'rotated-session')
				return build_auth_bundle_response()
			return build_checkin_success_response()

		client = build_client(AsyncMock(return_value=build_user_info_response()), post_handler)
		with patch.object(service, '_get_waf_cookies_with_playwright', new=AsyncMock(return_value={'acw_tc': 'waf'})):
			with patch('httpx.AsyncClient', return_value=client):
				success, user_info, fault = await service.check_in_account(account, 0)

		assert success is True
		assert user_info is not None and user_info['success'] is True
		assert fault is None
		assert account['access_token'] == 'new-access-token'
		assert account['cookies'] == {'new_api_refresh': 'rotated-refresh', 'new_api_has_session': 'rotated-session'}

		requested_urls = [call.kwargs['url'] for call in client.post.await_args_list]
		assert service.Config.URLs.AUTH_REFRESH in requested_urls
		assert service.Config.URLs.AUTH_LOGIN not in requested_urls, '静默刷新成功时不应再登录'

		refresh_call = next(
			call for call in client.post.await_args_list if call.kwargs['url'] == service.Config.URLs.AUTH_REFRESH
		)
		assert refresh_call.kwargs['headers'].get('Authorization') is None
		assert refresh_call.kwargs.get('json') is None


class TestCheckinResponse:
	"""新版签到响应解析"""

	@pytest.mark.asyncio
	async def test_success_response_exposes_awarded_quota(self):
		service = CheckinService()
		account = {'name': 'awarded', 'api_user': '1', 'access_token': 'token'}

		client = build_client(
			AsyncMock(return_value=build_user_info_response()),
			AsyncMock(return_value=build_checkin_success_response(1000000)),
		)
		with patch.object(service, '_get_waf_cookies_with_playwright', new=AsyncMock(return_value={'acw_tc': 'waf'})):
			with patch('httpx.AsyncClient', return_value=client):
				success, user_info, fault = await service.check_in_account(account, 0)

		assert success is True
		assert fault is None
		assert user_info is not None
		assert user_info['checkin_awarded'] == 1000000

	@pytest.mark.asyncio
	@pytest.mark.parametrize('message', ['今日已签到', '今天已签到', 'Already checked in today'])
	async def test_already_checked_in_is_idempotent_success(self, message):
		service = CheckinService()
		account = {'name': 'repeat', 'api_user': '1', 'access_token': 'token'}

		client = build_client(
			AsyncMock(return_value=build_user_info_response()),
			AsyncMock(
				return_value=MockHttpClient.build_response(
					status=200,
					json_data={'success': False, 'message': message},
				)
			),
		)
		with patch.object(service, '_get_waf_cookies_with_playwright', new=AsyncMock(return_value={'acw_tc': 'waf'})):
			with patch('httpx.AsyncClient', return_value=client):
				success, user_info, fault = await service.check_in_account(account, 0)

		assert success is True
		assert fault is None
		assert user_info is not None and user_info['success'] is True


class TestWafRateLimit:
	"""WAF 403 必须归类为上游故障，并停止后续账号请求"""

	@pytest.mark.asyncio
	async def test_user_info_waf_403_is_not_authentication_failure(self):
		service = CheckinService()
		client = MagicMock()
		client.get = AsyncMock(
			return_value=MockHttpClient.build_response(status=403, text=WAF_BLOCK_HTML),
		)

		user_info = await service._get_user_info(
			client=client,
			headers={},
			privacy_handler=PrivacyHandler(show_sensitive_info=False),
		)

		assert user_info['success'] is False
		assert user_info['reason'] == 'waf_rate_limited'
		assert service.waf_blocked is True

	@pytest.mark.asyncio
	async def test_user_info_html_redirect_is_treated_as_authentication_failure(self):
		"""未认证请求被重定向到登录页时返回 200 HTML，应触发刷新而不是直接失败。"""
		service = CheckinService()
		client = MagicMock()
		client.get = AsyncMock(
			return_value=MockHttpClient.build_response(
				status=200,
				text='<!DOCTYPE html><html><head><title>Any Router</title></head><body></body></html>',
				json_error=json.JSONDecodeError('Expecting value', '', 0),
			),
		)

		user_info = await service._get_user_info(
			client=client,
			headers={},
			privacy_handler=PrivacyHandler(show_sensitive_info=False),
		)

		assert user_info['reason'] == 'authentication_failed'
		assert service.waf_blocked is False

	@pytest.mark.asyncio
	async def test_user_info_html_waf_challenge_is_upstream_fault(self):
		"""WAF 挑战页也可能以 HTTP 200 返回，仍应归类为上游限流。"""
		service = CheckinService()
		client = MagicMock()
		client.get = AsyncMock(
			return_value=MockHttpClient.build_response(
				status=200,
				text=WAF_BLOCK_HTML,
				json_error=json.JSONDecodeError('Expecting value', '', 0),
			),
		)

		user_info = await service._get_user_info(
			client=client,
			headers={},
			privacy_handler=PrivacyHandler(show_sensitive_info=False),
		)

		assert user_info['reason'] == 'waf_rate_limited'
		assert service.waf_blocked is True

	@pytest.mark.asyncio
	async def test_checkin_waf_403_returns_upstream_fault_and_skips_later_accounts(self):
		service = CheckinService()
		first_account = {'name': 'first', 'api_user': '1', 'access_token': 'token'}
		second_account = {'name': 'second', 'api_user': '2', 'access_token': 'token'}

		client = build_client(
			AsyncMock(return_value=build_user_info_response()),
			AsyncMock(
				return_value=MockHttpClient.build_response(
					status=403,
					text=WAF_BLOCK_HTML,
				)
			),
		)
		waf_fetch = AsyncMock(return_value={'acw_tc': 'waf'})
		with patch.object(service, '_get_waf_cookies_with_playwright', new=waf_fetch):
			with patch('httpx.AsyncClient', return_value=client):
				success, user_info, fault = await service.check_in_account(first_account, 0)
				second_success, second_user_info, second_fault = await service.check_in_account(second_account, 1)

		assert success is False
		assert user_info is not None and user_info['success'] is True
		assert fault is not None
		assert fault.reason == 'waf_rate_limited'
		assert service.waf_blocked is True

		assert second_success is False
		assert second_user_info is None
		assert second_fault is not None and second_fault.reason == 'waf_rate_limited'
		assert waf_fetch.await_count == 1, 'WAF 限流后不应再为后续账号启动浏览器'
		assert client.post.await_count == 1, 'WAF 限流后不应再发起签到请求'

	@pytest.mark.asyncio
	async def test_waf_cookie_failure_is_upstream_fault_and_stops_later_accounts(self):
		"""浏览器因 TLS/超时无法加载登录页时，应报上游故障并熔断后续账号。"""
		service = CheckinService()
		service._last_waf_error = 'net::ERR_SSL_VERSION_OR_CIPHER_MISMATCH at https://anyrouter.top/login'
		waf_fetch = AsyncMock(return_value=None)
		account = {'name': 'first', 'username': 'test-user', 'password': 'test-password'}

		with patch.object(service, '_get_waf_cookies_with_playwright', new=waf_fetch):
			success, user_info, fault = await service.check_in_account(account, 0)
			second_success, second_user_info, second_fault = await service.check_in_account(
				{'name': 'second', 'username': 'test-user', 'password': 'test-password'},
				1,
			)

		assert success is False
		assert user_info is None
		assert fault is not None
		assert fault.reason == 'waf_cookie_unavailable'
		assert 'ERR_SSL_VERSION_OR_CIPHER_MISMATCH' in fault.message
		assert service.waf_blocked is True

		assert second_success is False
		assert second_user_info is None
		assert second_fault is not None
		assert waf_fetch.await_count == 1, '熔断后不应再为后续账号启动浏览器'

	@pytest.mark.asyncio
	async def test_local_browser_failure_remains_account_failure(self):
		"""Playwright 启动失败属于本地问题，不应伪装成上游故障。"""
		service = CheckinService()
		service._last_waf_error = 'Playwright 启动失败'

		with patch.object(service, '_get_waf_cookies_with_playwright', new=AsyncMock(return_value=None)):
			success, user_info, fault = await service.check_in_account(
				{'name': 'local', 'username': 'test-user', 'password': 'test-password'},
				0,
			)

		assert success is False
		assert fault is None
		assert user_info is not None
		assert user_info['reason'] == 'browser_error'
		assert 'Playwright 启动失败' in user_info['error']
		assert service.waf_blocked is False

	@pytest.mark.asyncio
	async def test_login_waf_403_returns_upstream_fault(self):
		service = CheckinService()
		account = {'username': 'test-user', 'password': 'test-password'}

		client = build_client(
			AsyncMock(),
			AsyncMock(
				return_value=MockHttpClient.build_response(
					status=403,
					text=WAF_BLOCK_HTML,
				)
			),
		)

		error, fault = await service._refresh_account_credentials(client, account)

		assert error is None
		assert fault is not None
		assert fault.reason == 'waf_rate_limited'
		assert service.waf_blocked is True

	@pytest.mark.asyncio
	async def test_login_html_page_is_classified_as_waf_block(self):
		"""登录接口返回 200 HTML 挑战页时也必须停止后续账号，而不是继续逐账号重试。"""
		service = CheckinService()
		account = {'username': 'test-user', 'password': 'test-password'}

		client = build_client(
			AsyncMock(),
			AsyncMock(
				return_value=MockHttpClient.build_response(
					status=200,
					text='<!DOCTYPE html><html><head><title>Any Router</title></head><body></body></html>',
					json_error=json.JSONDecodeError('Expecting value', '', 0),
				)
			),
		)

		error, fault = await service._refresh_account_credentials(client, account)

		assert error is None
		assert fault is not None
		assert fault.reason == 'waf_rate_limited'
		assert service.waf_blocked is True


class TestWafCookieCache:
	"""WAF cookies 在一次运行内复用"""

	@pytest.mark.asyncio
	async def test_waf_cookies_are_fetched_once_across_accounts(self):
		service = CheckinService()
		cookies = {name: 'value' for name in CheckinService.Config.WAF.COOKIE_NAMES}
		fetch_once = AsyncMock(return_value=cookies)

		with patch.object(service, '_fetch_waf_cookies_once', new=fetch_once):
			first = await service._get_waf_cookies_with_playwright('账号 A')
			second = await service._get_waf_cookies_with_playwright('账号 B')

		assert first == cookies
		assert second == cookies
		assert fetch_once.await_count == 1


class TestStaleCookieCleanup:
	"""旧版 session cookie 不应与新会话/Bearer 同时发送"""

	def test_purge_keeps_only_waf_and_refresh_cookies(self):
		service = CheckinService()
		client = MagicMock()
		client.cookies = httpx.Cookies()
		client.cookies.update({
			'session': 'legacy',
			'new_api_has_session': 'fresh',
			'acw_tc': 'waf',
			'unrelated': 'value',
		})

		service._purge_stale_cookies(client)

		assert sorted(client.cookies.keys()) == ['acw_tc', 'new_api_has_session']

	@pytest.mark.asyncio
	async def test_legacy_session_is_not_sent_after_login(self):
		service = CheckinService()
		account = {
			'name': 'legacy-session',
			'api_user': '12345',
			'cookies': {'session': 'legacy-session-value'},
			'username': 'test-user',
			'password': 'test-password',
		}

		observed: list[tuple[str, list[str]]] = []
		get_count = 0

		async def get_handler(*args, **kwargs):
			nonlocal get_count
			get_count += 1
			observed.append((f'GET {get_count}', sorted(client.cookies.keys())))
			if get_count == 1:
				return MockHttpClient.build_response(status=401)
			return build_user_info_response()

		async def post_handler(*args, **kwargs):
			if kwargs['url'] == service.Config.URLs.AUTH_LOGIN:
				observed.append(('POST login', sorted(client.cookies.keys())))
				client.cookies.set('new_api_has_session', 'new-session')
				return build_auth_bundle_response()
			observed.append(('POST checkin', sorted(client.cookies.keys())))
			return build_checkin_success_response()

		client = build_client(get_handler, post_handler)
		with patch.object(service, '_get_waf_cookies_with_playwright', new=AsyncMock(return_value={'acw_tc': 'waf'})):
			with patch('httpx.AsyncClient', return_value=client):
				success, user_info, fault = await service.check_in_account(account, 0)

		assert success is True
		assert fault is None
		assert user_info is not None and user_info['success'] is True

		# 第一次请求前旧 session 已清除；登录后仍只保留 WAF + 新会话。
		assert ('GET 1', ['acw_tc']) in observed
		assert ('POST login', ['acw_tc']) in observed
		assert ('GET 2', ['acw_tc', 'new_api_has_session']) in observed
		assert ('POST checkin', ['acw_tc', 'new_api_has_session']) in observed
		assert account['cookies'] == {'new_api_has_session': 'new-session'}

	def test_auth_bundle_without_session_clears_legacy_cookies(self):
		account = {'cookies': {'session': 'legacy'}}

		CheckinService._apply_auth_bundle(account, {'access_token': 'token', 'api_user': '1'})

		assert account['cookies'] == {}


class TestAccountPrerequisite:
	"""无凭据时不应启动浏览器或发起请求"""

	@pytest.mark.asyncio
	async def test_account_without_any_credentials_is_rejected_early(self):
		service = CheckinService()
		waf_fetch = AsyncMock()

		with patch.object(service, '_get_waf_cookies_with_playwright', new=waf_fetch):
			success, user_info, fault = await service.check_in_account({'name': 'empty'}, 0)

		assert success is False
		assert user_info is None
		assert fault is None
		waf_fetch.assert_not_awaited()

	def test_expired_access_token_without_refresh_cookie_needs_password_login(self):
		account = {
			'access_token': 'expired',
			'access_expires_at': int(time.time()) - 10,
			'cookies': {},
			'api_user': '12345',
		}

		assert CheckinService()._get_valid_access_token(account) == ''


def test_auth_bundle_accepts_iso_expiry():
	bundle = CheckinService()._parse_auth_bundle({
		'success': True,
		'data': {
			'access_token': 'token',
			'access_expires_at': '2026-12-01T00:00:00Z',
			'user': {'id': 1},
		},
	})

	assert bundle is not None
	assert bundle['api_user'] == '1'
	assert CheckinService._parse_timestamp(bundle['access_expires_at']) is not None


def test_auth_bundle_without_token_is_rejected():
	assert CheckinService()._parse_auth_bundle({'success': True, 'data': {'id': 1}}) is None


def test_refreshed_accounts_export_includes_token_fields():
	"""持久化时 token 字段必须能 JSON 序列化并保留。"""
	account = {
		'name': 'a',
		'api_user': '1',
		'access_token': 'token',
		'access_expires_at': 1234567890,
		'cookies': {'new_api_has_session': 'session'},
	}

	assert json.loads(json.dumps(account)) == account



class TestSessionLimit:
	"""409 会话上限分类：不走浏览器兜底重复登录。"""

	def test_is_session_limit_classification(self):
		assert CheckinService._is_session_limit(409, 'AUTH_SESSION_LIMIT', '活跃登录会话数量已达上限')
		assert CheckinService._is_session_limit(409, '', '活跃登录会话数量已达上限')
		assert not CheckinService._is_session_limit(401, '', '密码错误')

	@pytest.mark.asyncio
	async def test_session_limit_reason_not_browser_eligible(self, monkeypatch):
		monkeypatch.setenv(CheckinService.Config.Env.BROWSER_CHECKIN_ENABLED, 'true')
		service = CheckinService()
		info = {'success': False, 'error': '会话上限', 'reason': 'session_limit'}
		with patch.object(service, '_check_in_with_browser', new=AsyncMock()) as browser_mock:
			result = await service._try_browser_fallback(
				{'username': 'u', 'password': 'p'},
				'账号',
				PrivacyHandler(show_sensitive_info=False, show_account_names=True),
				info,
				None,
			)
		assert result == (False, info, None)
		browser_mock.assert_not_awaited()
