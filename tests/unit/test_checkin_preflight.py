import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from core.checkin_service import CheckinService
from tests.fixtures.mock_dependencies import DEFAULT_QUOTA, DEFAULT_USED_QUOTA, MockHttpClient

WAF_BLOCK_HTML = (
	'<!DOCTYPE html><html><head><title>403 Forbidden</title></head><body>'
	'<div>403</div><div>Sorry, you have been blocked</div>'
	'<p>Denied by http_ratelimit</p><p>RuleID: 21888958</p></body></html>'
)


def build_client(get_handler, post_handler):
	client = MagicMock()
	client.get = AsyncMock(side_effect=get_handler)
	client.post = AsyncMock(side_effect=post_handler)
	client.cookies = httpx.Cookies()
	client.__aenter__ = AsyncMock(return_value=client)
	client.__aexit__ = AsyncMock(return_value=None)
	return client


def build_user_info_response(quota=DEFAULT_QUOTA, used_quota=DEFAULT_USED_QUOTA):
	return MockHttpClient.build_response(
		status=200,
		json_data={
			'success': True,
			'data': {'quota': quota, 'used_quota': used_quota, 'display_name': '账号'},
		},
	)


def build_status_response(enabled=True, checked_in_today=None, success=True):
	stats = {}
	if checked_in_today is not None:
		stats['checked_in_today'] = checked_in_today
	return MockHttpClient.build_response(
		status=200,
		json_data={
			'success': success,
			'data': {'enabled': enabled, 'stats': stats},
		},
	)


def build_checkin_response(quota_awarded=500000, checkin_date=None):
	data = {'quota_awarded': quota_awarded}
	if checkin_date is not None:
		data['checkin_date'] = checkin_date
	return MockHttpClient.build_response(
		status=200,
		json_data={'success': True, 'data': data},
	)


async def run_checkin(service, account, get_responses, post_response):
	client = build_client(AsyncMock(side_effect=get_responses), AsyncMock(return_value=post_response))
	with patch.object(service, '_get_waf_cookies_with_playwright', new=AsyncMock(return_value={'acw_tc': 'waf'})):
		with patch('httpx.AsyncClient', return_value=client):
			result = await service.check_in_account(account, 0)
	return result, client


class TestCheckinStatusPreflight:
	"""GET /api/user/checkin 预检只用于减少重复 POST"""

	@pytest.mark.asyncio
	async def test_checked_in_today_skips_post_and_is_idempotent_success(self):
		service = CheckinService()
		account = {'name': 'done', 'api_user': '1', 'access_token': 'token'}

		(success, user_info, fault), client = await run_checkin(
			service,
			account,
			[build_user_info_response(), build_status_response(checked_in_today=True)],
			build_checkin_response(),
		)

		assert success is True
		assert fault is None
		assert user_info is not None and user_info['checkin_already_done'] is True
		client.post.assert_not_awaited()
		assert client.get.await_count == 2
		assert service.waf_blocked is False

	@pytest.mark.asyncio
	async def test_not_checked_in_today_posts_checkin(self):
		service = CheckinService()
		account = {'name': 'pending', 'api_user': '1', 'access_token': 'token'}

		(success, user_info, fault), client = await run_checkin(
			service,
			account,
			[
				build_user_info_response(),
				build_status_response(checked_in_today=False),
				build_user_info_response(quota=DEFAULT_QUOTA + 800000, used_quota=6000000),
			],
			build_checkin_response(quota_awarded=800000),
		)

		assert success is True
		assert fault is None
		assert user_info is not None and user_info['checkin_awarded'] == 800000
		assert user_info['quota'] == 51.6
		assert user_info['used_quota'] == 12.0
		assert [call.kwargs['url'] for call in client.get.call_args_list] == [
			service.Config.URLs.USER_INFO,
			service.Config.URLs.CHECKIN,
			service.Config.URLs.USER_INFO,
		]
		client.post.assert_awaited_once()

	@pytest.mark.asyncio
	async def test_non_json_success_response_refreshes_balance(self):
		service = CheckinService()
		account = {'name': 'legacy-success', 'api_user': '1', 'access_token': 'token'}
		post_response = MockHttpClient.build_response(
			status=200,
			text='check-in success',
			json_error=json.JSONDecodeError('Expecting value', '', 0),
		)

		(success, user_info, fault), client = await run_checkin(
			service,
			account,
			[
				build_user_info_response(),
				build_status_response(checked_in_today=False),
				build_user_info_response(quota=DEFAULT_QUOTA + 500000),
			],
			post_response,
		)

		assert success is True
		assert fault is None
		assert user_info is not None and user_info['quota'] == 51.0
		assert client.get.await_count == 3

	@pytest.mark.asyncio
	async def test_non_json_failure_response_does_not_refresh_balance(self):
		service = CheckinService()
		account = {'name': 'legacy-failure', 'api_user': '1', 'access_token': 'token'}
		post_response = MockHttpClient.build_response(
			status=200,
			text='maintenance in progress',
			json_error=json.JSONDecodeError('Expecting value', '', 0),
		)

		(success, user_info, fault), client = await run_checkin(
			service,
			account,
			[build_user_info_response(), build_status_response(checked_in_today=False)],
			post_response,
		)

		assert success is False
		assert fault is None
		assert user_info is not None and user_info['quota'] == 50.0
		assert client.get.await_count == 2

	@pytest.mark.asyncio
	async def test_disabled_checkin_skips_post(self):
		service = CheckinService()
		account = {'name': 'inactive', 'api_user': '1', 'access_token': 'token'}

		(success, user_info, fault), client = await run_checkin(
			service,
			account,
			[build_user_info_response(), build_status_response(enabled=False)],
			build_checkin_response(),
		)

		assert success is False
		assert fault is None
		assert user_info is not None and user_info['checkin_inactive'] is True
		client.post.assert_not_awaited()

	@pytest.mark.asyncio
	async def test_missing_status_fields_fall_through_to_post(self):
		"""接口字段演进或响应异常时不能擅自跳过签到。"""
		service = CheckinService()
		account = {'name': 'unknown', 'api_user': '1', 'access_token': 'token'}

		(success, user_info, fault), client = await run_checkin(
			service,
			account,
			[
				build_user_info_response(),
				build_status_response(checked_in_today=None),
				build_user_info_response(),
			],
			build_checkin_response(),
		)

		assert success is True
		assert fault is None
		client.post.assert_awaited_once()

	@pytest.mark.asyncio
	async def test_non_json_status_response_falls_through_to_post(self):
		service = CheckinService()
		account = {'name': 'html', 'api_user': '1', 'access_token': 'token'}
		html_response = MockHttpClient.build_response(
			status=200,
			text='<html><body>maintenance</body></html>',
			json_error=json.JSONDecodeError('Expecting value', '', 0),
		)

		(success, user_info, fault), client = await run_checkin(
			service,
			account,
			[build_user_info_response(), html_response, build_user_info_response()],
			build_checkin_response(),
		)

		assert success is True
		assert fault is None
		client.post.assert_awaited_once()

	@pytest.mark.asyncio
	async def test_post_checkin_refresh_failure_preserves_success(self):
		service = CheckinService()
		account = {'name': 'refresh-failed', 'api_user': '1', 'access_token': 'token'}

		with patch('core.checkin_service.logger.warning') as warning:
			(success, user_info, fault), client = await run_checkin(
				service,
				account,
				[
					build_user_info_response(),
					build_status_response(checked_in_today=False),
					MockHttpClient.build_response(status=503),
				],
				build_checkin_response(quota_awarded=800000),
			)

		assert success is True
		assert fault is None
		assert user_info is not None
		assert user_info['quota'] == 50.0
		assert user_info['used_quota'] == 10.0
		assert user_info['checkin_awarded'] == 800000
		assert service.waf_blocked is False
		assert client.post.await_count == 1
		warning.assert_called_once()
		assert '签到后余额刷新失败' in warning.call_args.args[0]

	@pytest.mark.asyncio
	async def test_status_waf_page_is_upstream_fault_and_stops_post(self):
		service = CheckinService()
		account = {'name': 'waf', 'api_user': '1', 'access_token': 'token'}
		waf_response = MockHttpClient.build_response(status=403, text=WAF_BLOCK_HTML)

		(success, user_info, fault), client = await run_checkin(
			service,
			account,
			[build_user_info_response(), waf_response],
			build_checkin_response(),
		)

		assert success is False
		assert user_info is not None and user_info['success'] is True
		assert fault is not None and fault.reason == 'waf_rate_limited'
		assert service.waf_blocked is True
		client.post.assert_not_awaited()

	@pytest.mark.asyncio
	async def test_status_5xx_is_upstream_fault(self):
		service = CheckinService()
		account = {'name': '5xx', 'api_user': '1', 'access_token': 'token'}
		error_response = MockHttpClient.build_response(status=503)

		(success, user_info, fault), client = await run_checkin(
			service,
			account,
			[build_user_info_response(), error_response],
			build_checkin_response(),
		)

		assert success is False
		assert fault is not None and fault.reason == 'upstream_server_error'
		client.post.assert_not_awaited()

	@pytest.mark.asyncio
	async def test_status_401_returns_authentication_failure(self, monkeypatch: pytest.MonkeyPatch):
		monkeypatch.delenv(CheckinService.Config.Env.BROWSER_CHECKIN_ENABLED, raising=False)
		service = CheckinService()
		account = {'name': 'expired', 'api_user': '1', 'access_token': 'token'}
		unauthorized = MockHttpClient.build_response(status=401)

		(success, user_info, fault), client = await run_checkin(
			service,
			account,
			[build_user_info_response(), unauthorized],
			build_checkin_response(),
		)

		assert success is False
		assert fault is None
		assert user_info is not None and user_info['reason'] == 'authentication_failed'
		client.post.assert_not_awaited()


class TestCheckinResultValidation:
	"""成功响应中的奖励与日期必须可信"""

	@pytest.mark.parametrize(
		'data',
		[
			{'quota_awarded': -1},
			{'quota_awarded': True},
			{'quota_awarded': '500000'},
			{'quota_awarded': 1.5},
			{'quota_awarded': float('nan')},
			{'checkin_date': '2026-13-01'},
			{'checkin_date': '2026/12/01'},
			{'checkin_date': 20261201},
		],
	)
	def test_malformed_success_fields_are_unverified(self, data):
		service = CheckinService()
		user_info = {'success': True}

		success, result_info, fault = service._handle_checkin_result(
			{'success': True, 'data': data},
			user_info,
			'账号',
		)

		assert success is False
		assert fault is None
		assert result_info is not None and result_info['checkin_unverified'] is True
		assert 'checkin_awarded' not in result_info

	def test_valid_success_fields_are_accepted(self):
		service = CheckinService()
		user_info = {'success': True}

		success, result_info, fault = service._handle_checkin_result(
			{'success': True, 'data': {'quota_awarded': 500000, 'checkin_date': '2026-12-01'}},
			user_info,
			'账号',
		)

		assert success is True
		assert fault is None
		assert result_info is not None and result_info['checkin_awarded'] == 500000

	def test_missing_optional_fields_still_succeed(self):
		service = CheckinService()

		success, _, fault = service._handle_checkin_result(
			{'success': True, 'data': None},
			{'success': True},
			'账号',
		)

		assert success is True
		assert fault is None


class TestCheckinMessageClassification:
	"""已签到/未开放/限流文案的分类"""

	def test_already_checked_message_sets_flag(self):
		service = CheckinService()
		user_info = {'success': True}

		success, result_info, fault = service._handle_checkin_result(
			{'success': False, 'message': '重复签到'},
			user_info,
			'账号',
		)

		assert success is True
		assert fault is None
		assert result_info is not None and result_info['checkin_already_done'] is True

	def test_inactive_message_is_account_failure_not_upstream_fault(self):
		service = CheckinService()
		user_info = {'success': True}

		success, result_info, fault = service._handle_checkin_result(
			{'success': False, 'message': '签到功能未开启'},
			user_info,
			'账号',
		)

		assert success is False
		assert fault is None
		assert result_info is not None and result_info['checkin_inactive'] is True

	def test_rate_limit_message_marks_waf_block(self):
		service = CheckinService()
		user_info = {'success': True}

		success, result_info, fault = service._handle_checkin_result(
			{'success': False, 'message': '请求次数过多，请稍后再试'},
			user_info,
			'账号',
		)

		assert success is False
		assert fault is not None and fault.reason == 'waf_rate_limited'
		assert result_info is not None
		assert service.waf_blocked is True
