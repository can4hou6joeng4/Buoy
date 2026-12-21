import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core.checkin_service import CheckinService
from core.privacy_handler import PrivacyHandler


def build_privacy_handler() -> PrivacyHandler:
	return PrivacyHandler(show_sensitive_info=False, show_account_names=True)


def build_auth_bundle_text(token: str = 'browser-token') -> str:
	return json.dumps({
		'success': True,
		'data': {
			'access_token': token,
			'access_expires_at': int(time.time()) + 900,
			'user': {'id': 999, 'username': 'browser-name'},
		},
	})


def build_user_info_text(
	quota: int = 10_000_000,
	used_quota: int = 2_000_000,
) -> str:
	return json.dumps({
		'success': True,
		'data': {
			'quota': quota,
			'used_quota': used_quota,
			'display_name': 'browser-name',
		},
	})


def build_checkin_text() -> str:
	return json.dumps({'success': True, 'data': {'quota_awarded': 500_000}})


def build_checkin_status_text(checked_in_today: bool = False) -> str:
	return json.dumps({
		'success': True,
		'data': {
			'enabled': True,
			'stats': {'checked_in_today': checked_in_today},
		},
	})


def build_browser_harness(evaluate_results, cookies=None):
	"""构造完整的 Playwright mock，返回 manager、page、context、browser。"""
	page = MagicMock()
	page.goto = AsyncMock()
	page.wait_for_selector = AsyncMock()
	page.wait_for_timeout = AsyncMock()
	_results = iter(evaluate_results)

	async def _evaluate(_script, arg=None):
		if arg and 'revoke-others' in str(arg.get('url', '')):
			return {'status': 200, 'text': '{"success":true}'}
		result = next(_results)
		if isinstance(result, Exception):
			raise result
		return result

	page.evaluate = AsyncMock(side_effect=_evaluate)

	if cookies is None:
		cookies = [
			{'name': 'acw_tc', 'value': 'waf'},
			{'name': 'cdn_sec_tc', 'value': 'waf'},
			{'name': 'acw_sc__v2', 'value': 'waf'},
			{'name': 'new_api_has_session', 'value': 'session-cookie'},
			{'name': 'new_api_refresh', 'value': 'refresh-cookie'},
		]

	context = MagicMock()
	context.cookies = AsyncMock(return_value=cookies)
	context.new_page = AsyncMock(return_value=page)
	context.close = AsyncMock()

	browser = MagicMock()
	browser.new_context = AsyncMock(return_value=context)
	browser.close = AsyncMock()

	playwright = MagicMock()
	playwright.chromium.launch = AsyncMock(return_value=browser)

	manager = MagicMock()
	manager.__aenter__ = AsyncMock(return_value=playwright)
	manager.__aexit__ = AsyncMock()

	return manager, page, context, browser


class TestBrowserFallbackEligibility:
	"""浏览器兜底的启用条件"""

	def test_enabled_by_default_in_action_config(self):
		assert CheckinService.Config.Env.BROWSER_CHECKIN_ENABLED == 'BROWSER_CHECKIN_ENABLED'

	@pytest.mark.parametrize('value', ['1', 'true', 'TRUE', 'yes', 'on'])
	def test_enabled_values(self, monkeypatch: pytest.MonkeyPatch, value: str):
		monkeypatch.setenv(CheckinService.Config.Env.BROWSER_CHECKIN_ENABLED, value)

		assert CheckinService()._browser_checkin_enabled() is True

	@pytest.mark.parametrize('value', ['0', 'false', 'FALSE', 'no', 'off'])
	def test_disabled_values(self, monkeypatch: pytest.MonkeyPatch, value: str):
		monkeypatch.setenv(CheckinService.Config.Env.BROWSER_CHECKIN_ENABLED, value)

		assert CheckinService()._browser_checkin_enabled() is False

	def test_disabled_when_env_absent(self, monkeypatch: pytest.MonkeyPatch):
		monkeypatch.delenv(CheckinService.Config.Env.BROWSER_CHECKIN_ENABLED, raising=False)

		assert CheckinService()._browser_checkin_enabled() is False

	def test_requires_username_and_password(self, monkeypatch: pytest.MonkeyPatch):
		monkeypatch.setenv(CheckinService.Config.Env.BROWSER_CHECKIN_ENABLED, 'true')
		service = CheckinService()

		assert service._can_use_browser_fallback({'username': 'u', 'password': 'p'}) is True
		assert service._can_use_browser_fallback({'username': 'u'}) is False
		assert service._can_use_browser_fallback({'access_token': 'token'}) is False

	def test_disabled_switch_blocks_fallback(self, monkeypatch: pytest.MonkeyPatch):
		monkeypatch.setenv(CheckinService.Config.Env.BROWSER_CHECKIN_ENABLED, 'false')

		assert CheckinService()._can_use_browser_fallback({'username': 'u', 'password': 'p'}) is False


class TestBrowserFallbackDispatch:
	"""接口失败后切换到浏览器模式的决策"""

	@pytest.mark.asyncio
	async def test_skips_browser_when_disabled(self, monkeypatch: pytest.MonkeyPatch):
		monkeypatch.setenv(CheckinService.Config.Env.BROWSER_CHECKIN_ENABLED, 'false')
		service = CheckinService()
		fallback_info = {'success': False, 'reason': 'waf_rate_limited'}
		fallback_fault = service._build_waf_fault()

		with patch.object(service, '_check_in_with_browser', new=AsyncMock()) as browser_mock:
			result = await service._try_browser_fallback(
				{'username': 'u', 'password': 'p'},
				'账号',
				build_privacy_handler(),
				fallback_info,
				fallback_fault,
			)

		assert result == (False, fallback_info, fallback_fault)
		browser_mock.assert_not_awaited()

	@pytest.mark.asyncio
	async def test_browser_success_enables_browser_mode_for_later_accounts(self, monkeypatch: pytest.MonkeyPatch):
		monkeypatch.setenv(CheckinService.Config.Env.BROWSER_CHECKIN_ENABLED, 'true')
		service = CheckinService()
		service._mark_waf_blocked()
		user_info = {'success': True, 'quota': 1.0, 'used_quota': 0.0}

		with patch.object(
			service,
			'_check_in_with_browser',
			new=AsyncMock(return_value=(True, user_info, None)),
		) as browser_mock:
			success, result_info, fault = await service._try_browser_fallback(
				{'username': 'u', 'password': 'p'},
				'账号',
				build_privacy_handler(),
				None,
				service._build_waf_fault(),
			)

		assert success is True
		assert result_info == user_info
		assert fault is None
		assert service.browser_mode is True
		assert service.waf_blocked is False
		browser_mock.assert_awaited_once()

	@pytest.mark.asyncio
	async def test_browser_local_failure_keeps_api_waf_block(self, monkeypatch: pytest.MonkeyPatch):
		"""浏览器兜底也无法恢复时，保留接口 WAF 熔断，避免后续账号继续撞限流。"""
		monkeypatch.setenv(CheckinService.Config.Env.BROWSER_CHECKIN_ENABLED, 'true')
		service = CheckinService()
		service._mark_waf_blocked()
		failure_info = {'success': False, 'error': '浏览器启动失败', 'reason': 'browser_error'}

		with patch.object(
			service,
			'_check_in_with_browser',
			new=AsyncMock(return_value=(False, failure_info, None)),
		):
			success, _, _ = await service._try_browser_fallback(
				{'username': 'u', 'password': 'p'},
				'账号',
				build_privacy_handler(),
				None,
				service._build_waf_fault(),
			)

		assert success is False
		assert service.browser_mode is False
		assert service.waf_blocked is True

	@pytest.mark.asyncio
	async def test_does_not_start_browser_for_non_eligible_errors(self, monkeypatch: pytest.MonkeyPatch):
		monkeypatch.setenv(CheckinService.Config.Env.BROWSER_CHECKIN_ENABLED, 'true')
		service = CheckinService()
		fallback_info = {'success': False, 'error': '数据库只读', 'reason': 'upstream_server_error'}

		with patch.object(service, '_check_in_with_browser', new=AsyncMock()) as browser_mock:
			result = await service._try_browser_fallback(
				{'username': 'u', 'password': 'p'},
				'账号',
				build_privacy_handler(),
				fallback_info,
				None,
			)

		assert result == (False, fallback_info, None)
		browser_mock.assert_not_awaited()


class TestBrowserUserInfoParsing:
	"""浏览器上下文获取用户信息的分类"""

	def test_success(self):
		service = CheckinService()

		user_info = service._parse_browser_user_info(
			{'status': 200, 'text': build_user_info_text()},
			build_privacy_handler(),
		)

		assert user_info['success'] is True
		assert user_info['quota'] == 20.0
		assert user_info['used_quota'] == 4.0
		assert user_info['account_name'] == 'browser-name'

	def test_html_challenge_is_waf_not_credential_failure(self):
		service = CheckinService()

		user_info = service._parse_browser_user_info(
			{'status': 200, 'text': '<html><script>var arg1="x";document.cookie="acw_sc__v2=..."</script></html>'},
			build_privacy_handler(),
		)

		assert user_info['reason'] == 'waf_rate_limited'
		assert 'WAF' in user_info['error']

	def test_http_401_is_authentication_failure(self):
		service = CheckinService()

		user_info = service._parse_browser_user_info(
			{'status': 401, 'text': '{"success":false,"message":"未登录"}'},
			build_privacy_handler(),
		)

		assert user_info['reason'] == 'authentication_failed'

	def test_non_html_invalid_json_is_browser_error(self):
		service = CheckinService()

		user_info = service._parse_browser_user_info(
			{'status': 200, 'text': 'not-json'},
			build_privacy_handler(),
		)

		assert user_info['reason'] == 'browser_error'


class TestBrowserFlow:
	"""完整浏览器会话签到流程"""

	@pytest.mark.asyncio
	async def test_success_persists_credentials_and_checks_in(self):
		service = CheckinService()
		account = {'username': 'u', 'password': 'p'}
		manager, page, _, _ = build_browser_harness([
			{'status': 200, 'text': build_auth_bundle_text()},
			{'status': 200, 'text': build_user_info_text()},
			{'status': 200, 'text': build_checkin_status_text()},
			{'status': 200, 'text': build_checkin_text()},
			{'status': 200, 'text': build_user_info_text(quota=10_500_000, used_quota=2_250_000)},
		])

		with patch('core.checkin_service.async_playwright', return_value=manager):
			success, user_info, fault = await service._check_in_with_browser(
				account,
				'账号',
				build_privacy_handler(),
			)

		assert success is True
		assert fault is None
		assert user_info is not None and user_info['quota'] == 21.0
		assert user_info['used_quota'] == 4.5
		assert user_info['checkin_awarded'] == 500_000.0
		assert account['access_token'] == 'browser-token'
		assert account['api_user'] == '999'
		assert account['cookies'] == {'new_api_refresh': 'refresh-cookie', 'new_api_has_session': 'session-cookie'}
		assert account['name'] == 'browser-name'
		assert service.refreshed_credentials_count == 1
		assert service.updated_accounts_count == 1

		calls = page.evaluate.await_args_list
		assert len(calls) == 6, '应依次调用登录、撤销其他会话、用户信息、签到状态、签到、签到后用户信息'
		login_arg = calls[0].args[1]
		assert login_arg['url'] == '/api/user/login?turnstile='
		assert login_arg['options']['method'] == 'POST'
		assert 'username' in json.loads(login_arg['options']['body'])
		assert calls[1].args[1]['url'] == '/api/user/sessions/revoke-others'
		status_arg = calls[3].args[1]
		assert status_arg['url'] == service.Config.URLs.CHECKIN
		assert 'method' not in status_arg['options'], '状态预检必须是 GET'
		checkin_arg = calls[4].args[1]
		assert checkin_arg['url'] == service.Config.URLs.CHECKIN
		assert checkin_arg['options']['method'] == 'POST'
		assert checkin_arg['options']['headers']['Authorization'] == 'Bearer browser-token'
		refresh_arg = calls[5].args[1]
		assert refresh_arg['url'] == '/api/user/self'
		assert 'method' not in refresh_arg['options']
		assert refresh_arg['options']['headers']['Authorization'] == 'Bearer browser-token'

	@pytest.mark.asyncio
	async def test_preflight_already_checked_in_skips_post(self):
		"""浏览器流程同样先读状态；已签到时不再重复 POST。"""
		service = CheckinService()
		manager, page, _, _ = build_browser_harness([
			{'status': 200, 'text': build_auth_bundle_text()},
			{'status': 200, 'text': build_user_info_text()},
			{'status': 200, 'text': build_checkin_status_text(checked_in_today=True)},
		])

		with patch('core.checkin_service.async_playwright', return_value=manager):
			success, user_info, fault = await service._check_in_with_browser(
				{'username': 'u', 'password': 'p'},
				'账号',
				build_privacy_handler(),
			)

		assert success is True
		assert fault is None
		assert user_info is not None and user_info['checkin_already_done'] is True
		assert page.evaluate.await_count == 4
		status_arg = page.evaluate.await_args_list[3].args[1]
		assert status_arg['url'] == service.Config.URLs.CHECKIN
		assert 'method' not in status_arg['options']

	@pytest.mark.asyncio
	async def test_preflight_disabled_checkin_skips_post(self):
		service = CheckinService()
		manager, page, _, _ = build_browser_harness([
			{'status': 200, 'text': build_auth_bundle_text()},
			{'status': 200, 'text': build_user_info_text()},
			{
				'status': 200,
				'text': json.dumps({'success': True, 'data': {'enabled': False, 'stats': {}}}),
			},
		])

		with patch('core.checkin_service.async_playwright', return_value=manager):
			success, user_info, fault = await service._check_in_with_browser(
				{'username': 'u', 'password': 'p'},
				'账号',
				build_privacy_handler(),
			)

		assert success is False
		assert fault is None
		assert user_info is not None and user_info['checkin_inactive'] is True
		assert page.evaluate.await_count == 4

	@pytest.mark.asyncio
	async def test_preflight_timeout_falls_through_to_post(self):
		"""状态预检只是优化；超时后必须继续签到，不能熔断后续账号。"""
		service = CheckinService()
		manager, page, _, _ = build_browser_harness([
			{'status': 200, 'text': build_auth_bundle_text()},
			{'status': 200, 'text': build_user_info_text()},
			Exception('Page.evaluate: TimeoutError: signal timed out'),
			{'status': 200, 'text': build_checkin_text()},
			{'status': 200, 'text': build_user_info_text(quota=10_500_000)},
		])

		with patch('core.checkin_service.async_playwright', return_value=manager):
			success, user_info, fault = await service._check_in_with_browser(
				{'username': 'u', 'password': 'p'},
				'账号',
				build_privacy_handler(),
			)

		assert success is True
		assert fault is None
		assert user_info is not None
		assert user_info['checkin_awarded'] == 500_000.0
		assert user_info['quota'] == 21.0
		assert service.waf_blocked is False
		assert page.evaluate.await_count == 6
		checkin_arg = page.evaluate.await_args_list[4].args[1]
		assert checkin_arg['options']['method'] == 'POST'
		refresh_arg = page.evaluate.await_args_list[5].args[1]
		assert refresh_arg['url'] == '/api/user/self'

	@pytest.mark.asyncio
	async def test_post_checkin_refresh_failure_preserves_success(self):
		service = CheckinService()
		manager, page, _, _ = build_browser_harness([
			{'status': 200, 'text': build_auth_bundle_text()},
			{'status': 200, 'text': build_user_info_text()},
			{'status': 200, 'text': build_checkin_status_text()},
			{'status': 200, 'text': build_checkin_text()},
			{'status': 503, 'text': ''},
		])

		with patch('core.checkin_service.logger.warning') as warning:
			with patch('core.checkin_service.async_playwright', return_value=manager):
				success, user_info, fault = await service._check_in_with_browser(
					{'username': 'u', 'password': 'p'},
					'账号',
					build_privacy_handler(),
				)

		assert success is True
		assert fault is None
		assert user_info is not None
		assert user_info['quota'] == 20.0
		assert user_info['used_quota'] == 4.0
		assert user_info['checkin_awarded'] == 500_000.0
		assert service.waf_blocked is False
		assert page.evaluate.await_count == 6
		warning.assert_called_once()
		assert '签到后余额刷新失败' in warning.call_args.args[0]

	@pytest.mark.asyncio
	async def test_login_waf_challenge_returns_upstream_fault(self):
		service = CheckinService()
		manager, page, _, _ = build_browser_harness([
			{'status': 200, 'text': '<html><script>var arg1="x";document.cookie="acw_sc__v2=..."</script></html>'},
		])

		with patch('core.checkin_service.async_playwright', return_value=manager):
			success, user_info, fault = await service._check_in_with_browser(
				{'username': 'u', 'password': 'p'},
				'账号',
				build_privacy_handler(),
			)

		assert success is False
		assert user_info is None
		assert fault is not None and fault.reason == 'waf_rate_limited'
		assert service.waf_blocked is True
		assert page.evaluate.await_count == 1

	@pytest.mark.asyncio
	async def test_missing_waf_cookies_is_local_browser_error(self):
		service = CheckinService()
		manager, _, _, _ = build_browser_harness([], cookies=[])

		with patch('core.checkin_service.async_playwright', return_value=manager), patch.object(
			service,
			'_wait_for_waf_cookies',
			new=AsyncMock(return_value={}),
		):
			success, user_info, fault = await service._check_in_with_browser(
				{'username': 'u', 'password': 'p'},
				'账号',
				build_privacy_handler(),
			)

		assert success is False
		assert fault is None
		assert user_info is not None and user_info['reason'] == 'browser_error'
		assert service.waf_blocked is False

	@pytest.mark.asyncio
	async def test_login_business_error_is_credential_failure(self):
		service = CheckinService()
		manager, _, _, _ = build_browser_harness([
			{'status': 200, 'text': json.dumps({'success': False, 'message': '用户名或密码错误'})},
		])

		with patch('core.checkin_service.async_playwright', return_value=manager):
			success, user_info, fault = await service._check_in_with_browser(
				{'username': 'u', 'password': 'p'},
				'账号',
				build_privacy_handler(),
			)

		assert success is False
		assert fault is None
		assert user_info is not None and user_info['reason'] == 'credential_refresh_failed'

	@pytest.mark.asyncio
	async def test_login_turnstile_error_is_not_credential_failure(self):
		"""站点开启 Turnstile 时，浏览器 fetch 登录会失败，但不应误报账号密码错误。"""
		service = CheckinService()
		manager, _, _, _ = build_browser_harness([
			{'status': 200, 'text': json.dumps({'success': False, 'message': 'Turnstile token 为空'})},
		])

		with patch('core.checkin_service.async_playwright', return_value=manager):
			success, user_info, fault = await service._check_in_with_browser(
				{'username': 'u', 'password': 'p'},
				'账号',
				build_privacy_handler(),
			)

		assert success is False
		assert fault is None
		assert user_info is not None and user_info['reason'] == 'browser_error'
		assert '交互式验证' in user_info['error']

	@pytest.mark.asyncio
	async def test_login_5xx_is_upstream_fault(self):
		service = CheckinService()
		manager, _, _, _ = build_browser_harness([{'status': 502, 'text': 'bad gateway'}])

		with patch('core.checkin_service.async_playwright', return_value=manager):
			success, user_info, fault = await service._check_in_with_browser(
				{'username': 'u', 'password': 'p'},
				'账号',
				build_privacy_handler(),
			)

		assert success is False
		assert user_info is None
		assert fault is not None and fault.reason == 'upstream_server_error'
		assert service.waf_blocked is False

	@pytest.mark.asyncio
	async def test_user_info_5xx_is_upstream_fault(self):
		service = CheckinService()
		manager, _, _, _ = build_browser_harness([
			{'status': 200, 'text': build_auth_bundle_text()},
			{'status': 503, 'text': 'service unavailable'},
		])

		with patch('core.checkin_service.async_playwright', return_value=manager):
			success, user_info, fault = await service._check_in_with_browser(
				{'username': 'u', 'password': 'p'},
				'账号',
				build_privacy_handler(),
			)

		assert success is False
		assert user_info is not None and user_info['reason'] == 'http_error'
		assert fault is not None and fault.reason == 'upstream_server_error'

	@pytest.mark.asyncio
	async def test_checkin_5xx_is_upstream_fault(self):
		service = CheckinService()
		manager, _, _, _ = build_browser_harness([
			{'status': 200, 'text': build_auth_bundle_text()},
			{'status': 200, 'text': build_user_info_text()},
			{'status': 200, 'text': build_checkin_status_text()},
			{'status': 500, 'text': 'internal error'},
		])

		with patch('core.checkin_service.async_playwright', return_value=manager):
			success, user_info, fault = await service._check_in_with_browser(
				{'username': 'u', 'password': 'p'},
				'账号',
				build_privacy_handler(),
			)

		assert success is False
		assert user_info is not None and user_info['success'] is True
		assert fault is not None and fault.reason == 'upstream_server_error'


class TestBrowserExceptionClassification:
	"""浏览器异常应区分上游故障和本地环境问题"""

	def test_tls_error_is_upstream_fault(self):
		service = CheckinService()

		success, user_info, fault = service._classify_browser_exception(
			Exception('net::ERR_SSL_VERSION_OR_CIPHER_MISMATCH at https://anyrouter.top/sign-in'),
			'账号',
		)

		assert success is False
		assert user_info is None
		assert fault is not None and fault.reason == 'browser_upstream_fault'
		assert service.waf_blocked is True

	def test_playwright_launch_error_is_browser_error(self):
		service = CheckinService()

		success, user_info, fault = service._classify_browser_exception(
			Exception("Executable doesn't exist at chromium"),
			'账号',
		)

		assert success is False
		assert fault is None
		assert user_info is not None and user_info['reason'] == 'browser_error'
		assert service.waf_blocked is False


class TestWafChallengeDetection:
	"""ESA 200 HTML 挑战页也应被识别为上游 WAF"""

	def test_challenge_page_is_waf_block_response(self):
		response = MagicMock()
		response.status_code = 200
		response.text = '<html><script>var arg1="x";document.cookie="acw_sc__v2=..."</script></html>'

		assert CheckinService()._is_waf_block_response(response) is True

	@pytest.mark.asyncio
	async def test_user_info_challenge_page_stops_run(self):
		service = CheckinService()
		response = MagicMock()
		response.status_code = 200
		response.text = '<html><script>var arg1="x";document.cookie="acw_sc__v2=..."</script></html>'
		response.json.side_effect = json.JSONDecodeError('Expecting value', '', 0)
		client = MagicMock()
		client.get = AsyncMock(return_value=response)

		user_info = await service._get_user_info(
			client=client,
			headers={},
			privacy_handler=build_privacy_handler(),
		)

		assert user_info['reason'] == 'waf_rate_limited'
		assert service.waf_blocked is True
