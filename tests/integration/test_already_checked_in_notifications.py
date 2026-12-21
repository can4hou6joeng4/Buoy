from unittest.mock import AsyncMock, Mock, call

import pytest

from application import Application
from core.checkin_service import CheckinService
from tests.fixtures.data import STANDARD_ACCOUNTS

SKIP_REASON = '今日所有账号已签到，跳过重复成功通知'


def _success_result(*, already_done=True, quota=100.0, used=10.0, awarded=None):
	user_info = {
		'success': True,
		'quota': quota,
		'used_quota': used,
		'checkin_already_done': already_done,
	}
	if awarded is not None:
		user_info['checkin_awarded'] = awarded
	return True, user_info, None


@pytest.fixture
def app_factory(accounts_env, clean_notification_env, tmp_path, monkeypatch):
	"""只使用测试账号和临时余额缓存，所有外部服务及凭据导出均替换为 mock。"""
	accounts_env(STANDARD_ACCOUNTS)
	monkeypatch.setenv('ACCOUNT_DELAY_SECONDS', '0')
	monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary.md'))

	def create(results, triggers=None):
		if triggers is None:
			monkeypatch.delenv('NOTIFY_TRIGGERS', raising=False)
		else:
			monkeypatch.setenv('NOTIFY_TRIGGERS', triggers)
		app = Application()
		app.balance_manager.balance_hash_file = tmp_path / 'balance_hash.txt'
		monkeypatch.setattr(
			app.checkin_service,
			'check_infrastructure',
			AsyncMock(
				return_value=CheckinService.InfrastructureCheckResult(
					available=True,
					reason='available',
					message='Mock login page is reachable',
					attempts=1,
				)
			),
		)
		monkeypatch.setattr(app.checkin_service, 'check_in_account', AsyncMock(side_effect=results))
		monkeypatch.setattr(app.notification_kit, 'push_message', AsyncMock())
		monkeypatch.setattr(app.notification_kit, 'push_raw_message', AsyncMock(return_value=True))
		monkeypatch.setattr(app.github_reporter, 'generate_summary', Mock())
		monkeypatch.setattr(app, '_export_refreshed_accounts', Mock(return_value=True))
		return app

	return create


def _seed_balances(app, quota=100.0, used=10.0):
	app.balance_manager.save_balance_hash(
		{
			app.balance_manager.generate_account_key(account['api_user']): {
				'hash': app.balance_manager.generate_balance_hash(quota, used),
				'quota': quota,
				'used': used,
			}
			for account in STANDARD_ACCOUNTS
		}
	)


async def _run(app):
	with pytest.raises(SystemExit) as exc_info:
		await app.run()
	assert exc_info.value.code == 0
	app.checkin_service.check_infrastructure.assert_awaited_once_with()
	app._export_refreshed_accounts.assert_called_once()
	exported_accounts = app._export_refreshed_accounts.call_args.args[0]
	assert [account['api_user'] for account in exported_accounts] == [
		account['api_user'] for account in STANDARD_ACCOUNTS
	]
	assert app.checkin_service.check_in_account.await_args_list == [
		call(account, index) for index, account in enumerate(exported_accounts)
	]
	app.github_reporter.generate_summary.assert_called_once()


class TestAlreadyCheckedInNotifications:
	@pytest.mark.asyncio
	@pytest.mark.parametrize('quota,used', [(120.0, 10.0), (100.0, 15.0)])
	async def test_all_already_done_updates_changed_balance_without_notification(self, app_factory, quota, used):
		"""余额或用量变化仍写入缓存，但已签到账号不会再次产生成功通知。"""
		app = app_factory([_success_result(quota=quota, used=used) for _ in STANDARD_ACCOUNTS])
		_seed_balances(app)

		await _run(app)

		app.notification_kit.push_message.assert_not_awaited()
		app.notification_kit.push_raw_message.assert_not_awaited()
		balances = app.balance_manager.load_balance_hash()
		assert balances is not None
		assert len(balances) == len(STANDARD_ACCOUNTS)
		for account in STANDARD_ACCOUNTS:
			assert balances[app.balance_manager.generate_account_key(account['api_user'])] == {
				'hash': app.balance_manager.generate_balance_hash(quota, used),
				'quota': quota,
				'used': used,
			}
		summary = app.github_reporter.generate_summary.call_args.kwargs
		assert summary['success_count'] == len(STANDARD_ACCOUNTS)
		assert summary['notify_sent'] is False
		assert summary['notify_reasons'] == [SKIP_REASON]

	@pytest.mark.asyncio
	@pytest.mark.parametrize('triggers', [None, 'success', 'first_seen'])
	async def test_all_already_done_first_seen_only_establishes_baseline(self, app_factory, triggers):
		"""即使首次运行和新增账号触发器命中，也只建立余额基线。"""
		app = app_factory([_success_result() for _ in STANDARD_ACCOUNTS], triggers)

		await _run(app)

		app.notification_kit.push_message.assert_not_awaited()
		app.notification_kit.push_raw_message.assert_not_awaited()
		balances = app.balance_manager.load_balance_hash()
		assert balances is not None
		assert len(balances) == len(STANDARD_ACCOUNTS)
		assert app.github_reporter.generate_summary.call_args.kwargs['notify_reasons'] == [SKIP_REASON]

	@pytest.mark.asyncio
	async def test_suppressed_notification_still_exports_refreshed_credentials(self, app_factory):
		"""去重只影响通知；账号刷新后的凭据仍交给原有导出流程。"""
		app = app_factory([], 'success')

		async def check_in(account, index):
			if index == 0:
				account['cookies'] = 'session=mock_refreshed'
				app.checkin_service.updated_accounts_count = 1
			return _success_result()

		app.checkin_service.check_in_account.side_effect = check_in

		await _run(app)

		app.notification_kit.push_message.assert_not_awaited()
		app.notification_kit.push_raw_message.assert_not_awaited()
		exported_accounts = app._export_refreshed_accounts.call_args.args[0]
		assert exported_accounts[0]['cookies'] == 'session=mock_refreshed'
		assert app.checkin_service.updated_accounts_count == 1
		assert STANDARD_ACCOUNTS[0]['cookies'] == 'session=test_a'

	@pytest.mark.asyncio
	@pytest.mark.parametrize('fresh_account_index', [0, 1])
	@pytest.mark.parametrize('triggers', [None, 'success', 'balance_changed'])
	async def test_mixed_already_done_and_new_checkin_notifies_with_reward(
		self, app_factory, fresh_account_index, triggers
	):
		"""任一账号新签到就保留正常通知，并把本次奖励传入通知数据。"""
		results = [_success_result() for _ in STANDARD_ACCOUNTS]
		results[fresh_account_index] = _success_result(already_done=False, quota=101.5, awarded=750000)
		app = app_factory(results, triggers)
		_seed_balances(app)

		await _run(app)

		app.notification_kit.push_message.assert_awaited_once()
		app.notification_kit.push_raw_message.assert_not_awaited()
		notification = app.notification_kit.push_message.await_args.args[0]
		assert notification.stats.success_count == 2
		assert notification.stats.failed_count == 0
		assert notification.accounts[fresh_account_index].checkin_awarded == 1.5
		assert notification.accounts[fresh_account_index].balance_changed is True
		assert notification.accounts[1 - fresh_account_index].checkin_awarded is None
		assert notification.accounts[1 - fresh_account_index].balance_changed is False

	@pytest.mark.asyncio
	async def test_default_triggers_notify_new_checkin_without_balance_change(self, app_factory):
		"""真实签到成功即使余额未变化，也应由默认 success 触发器发送一次通知。"""
		app = app_factory([_success_result(already_done=False) for _ in STANDARD_ACCOUNTS])
		_seed_balances(app)

		await _run(app)

		app.notification_kit.push_message.assert_awaited_once()
		app.notification_kit.push_raw_message.assert_not_awaited()
		notification = app.notification_kit.push_message.await_args.args[0]
		assert notification.stats.success_count == len(STANDARD_ACCOUNTS)
		assert all(account.balance_changed is False for account in notification.accounts)
		assert app.github_reporter.generate_summary.call_args.kwargs['notify_reasons'] == ['账号成功']

	@pytest.mark.asyncio
	@pytest.mark.parametrize(
		'marker_fields',
		[
			pytest.param({}, id='missing'),
			pytest.param({'checkin_already_done': False}, id='false'),
			pytest.param({'checkin_already_done': None}, id='none'),
			pytest.param({'checkin_already_done': 1}, id='truthy-integer'),
			pytest.param({'checkin_already_done': 'true'}, id='truthy-string'),
		],
	)
	async def test_success_requires_explicit_true_marker_to_be_suppressed(self, app_factory, marker_fields):
		"""缺失或非 True 的标记不能把成功结果误判成已签到。"""
		unmarked_info = {'success': True, 'quota': 100.0, 'used_quota': 10.0, **marker_fields}
		app = app_factory([_success_result(), (True, unmarked_info, None)], 'success')
		_seed_balances(app)

		await _run(app)

		app.notification_kit.push_message.assert_awaited_once()
		app.notification_kit.push_raw_message.assert_not_awaited()
		assert app.notification_kit.push_message.await_args.args[0].stats.success_count == 2

	@pytest.mark.asyncio
	@pytest.mark.parametrize(
		'failed_result,expected_status',
		[
			pytest.param(
				(False, {'success': False, 'error': 'Mock check-in rejected', 'checkin_already_done': True}, None),
				'failed',
				id='account-failure',
			),
			pytest.param(
				(
					False,
					{'success': False, 'reason': 'authentication_failed', 'error': 'Mock credentials expired'},
					None,
				),
				'credential_expired',
				id='credential-failure',
			),
			pytest.param(RuntimeError('Mock account processing failed'), 'failed', id='exception'),
		],
	)
	async def test_already_done_account_does_not_hide_another_account_failure(
		self, app_factory, failed_result, expected_status
	):
		"""成功账号已签到也不能让另一个账号的失败或处理异常静默。"""
		app = app_factory([_success_result(), failed_result], 'failed')
		_seed_balances(app)

		await _run(app)

		app.notification_kit.push_message.assert_awaited_once()
		app.notification_kit.push_raw_message.assert_not_awaited()
		notification = app.notification_kit.push_message.await_args.args[0]
		assert notification.stats.success_count == 1
		assert notification.stats.failed_count == 1
		assert [account.status for account in notification.accounts] == ['success', expected_status]
		assert SKIP_REASON not in app.github_reporter.generate_summary.call_args.kwargs['notify_reasons']

	@pytest.mark.asyncio
	@pytest.mark.parametrize('triggers', ['failed', 'success'])
	async def test_already_done_account_does_not_hide_upstream_fault(self, app_factory, triggers):
		"""上游故障在模板或独立告警中保留，不受其他账号已签到影响。"""
		fault = CheckinService.UpstreamFault(reason='upstream_server_error', message='Mock upstream HTTP 503')
		app = app_factory([_success_result(), (False, None, fault)], triggers)
		_seed_balances(app)

		await _run(app)

		if triggers == 'failed':
			app.notification_kit.push_message.assert_not_awaited()
			app.notification_kit.push_raw_message.assert_awaited_once()
			kwargs = app.notification_kit.push_raw_message.await_args.kwargs
			assert kwargs['title'] == 'AnyRouter 上游服务故障'
			assert fault.message in kwargs['content']
			assert '1/2 个账号本次未能签到' in kwargs['content']
		else:
			app.notification_kit.push_message.assert_awaited_once()
			app.notification_kit.push_raw_message.assert_not_awaited()
			notification = app.notification_kit.push_message.await_args.args[0]
			assert notification.stats.success_count == 1
			assert notification.stats.failed_count == 0
			assert notification.stats.upstream_fault_count == 1
			assert notification.upstream_fault_message == fault.message
		assert SKIP_REASON not in app.github_reporter.generate_summary.call_args.kwargs['notify_reasons']

	@pytest.mark.asyncio
	@pytest.mark.parametrize(
		'triggers,expected_notify',
		[('never', False), ('always', True), ('never,always', False), ('always,success', True)],
	)
	async def test_never_and_always_priority_with_all_accounts_already_done(
		self, app_factory, triggers, expected_notify
	):
		"""never 始终关闭通知，always 显式覆盖已签到成功去重。"""
		app = app_factory([_success_result(quota=120.0) for _ in STANDARD_ACCOUNTS], triggers)
		_seed_balances(app)

		await _run(app)

		assert app.notification_kit.push_message.await_count == int(expected_notify)
		app.notification_kit.push_raw_message.assert_not_awaited()
		summary = app.github_reporter.generate_summary.call_args.kwargs
		assert summary['notify_sent'] is expected_notify
		if not expected_notify:
			assert summary['notify_reasons'] == ['配置了 never 触发器']

	@pytest.mark.asyncio
	@pytest.mark.parametrize('triggers', [None, 'success'])
	async def test_new_checkin_on_next_service_day_notifies_again(self, app_factory, monkeypatch, triggers):
		"""新签到、同日已签到、次日新签到依服务结果分别通知、跳过、再次通知。"""
		for timestamp, already_done, expected_notify in [
			('2026-01-01 08:00:00', False, True),
			('2026-01-01 09:00:00', True, False),
			('2026-01-02 08:00:00', False, True),
		]:
			app = app_factory(
				[
					_success_result(already_done=already_done, awarded=None if already_done else 500000)
					for _ in STANDARD_ACCOUNTS
				],
				triggers,
			)
			monkeypatch.setattr(app, '_build_timestamp', Mock(return_value=(timestamp, 'CST')))

			await _run(app)

			assert app.notification_kit.push_message.await_count == int(expected_notify)
			app.notification_kit.push_raw_message.assert_not_awaited()
			if expected_notify:
				notification = app.notification_kit.push_message.await_args.args[0]
				assert notification.timestamp == timestamp
				assert [account.checkin_awarded for account in notification.accounts] == [1.0, 1.0]
			else:
				assert app.github_reporter.generate_summary.call_args.kwargs['notify_reasons'] == [SKIP_REASON]
