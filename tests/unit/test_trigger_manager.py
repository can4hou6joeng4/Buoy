from pathlib import Path

import pytest

from notif import NotifyTrigger, NotifyTriggerManager


class TestNotifyTriggerManager:
	"""测试 NotifyTriggerManager 类"""

	@pytest.mark.parametrize(
		'env_value,expected_triggers',
		[
			# 测试默认值（未配置）
			(
				None,
				{NotifyTrigger.FAILED, NotifyTrigger.BALANCE_CHANGED, NotifyTrigger.FIRST_SEEN, NotifyTrigger.SUCCESS},
			),
			# 测试单个触发器
			('always', {NotifyTrigger.ALWAYS}),
			('first_seen', {NotifyTrigger.FIRST_SEEN}),
			# 测试多个触发器
			('success,failed,first_seen', {NotifyTrigger.SUCCESS, NotifyTrigger.FAILED, NotifyTrigger.FIRST_SEEN}),
			# 测试带空格
			(' success , balance_changed ', {NotifyTrigger.SUCCESS, NotifyTrigger.BALANCE_CHANGED}),
			# 测试无效触发器（使用默认值）
			(
				'invalid',
				{NotifyTrigger.FAILED, NotifyTrigger.BALANCE_CHANGED, NotifyTrigger.FIRST_SEEN, NotifyTrigger.SUCCESS},
			),
			# 测试空字符串（使用默认值）
			(
				'',
				{NotifyTrigger.FAILED, NotifyTrigger.BALANCE_CHANGED, NotifyTrigger.FIRST_SEEN, NotifyTrigger.SUCCESS},
			),
			# 测试大小写不敏感
			('ALWAYS', {NotifyTrigger.ALWAYS}),
			('Success,Failed', {NotifyTrigger.SUCCESS, NotifyTrigger.FAILED}),
			# 测试混合有效和无效触发器
			('success,invalid,failed', {NotifyTrigger.SUCCESS, NotifyTrigger.FAILED}),
		],
	)
	def test_trigger_parsing(
		self,
		monkeypatch: pytest.MonkeyPatch,
		env_value: str | None,
		expected_triggers: set[NotifyTrigger],
	) -> None:
		"""测试触发器解析逻辑（包括边界情况）"""
		if env_value is None:
			monkeypatch.delenv('NOTIFY_TRIGGERS', raising=False)
		else:
			monkeypatch.setenv('NOTIFY_TRIGGERS', env_value)

		manager = NotifyTriggerManager()
		assert manager.triggers == expected_triggers

	def test_default_triggers_notify_on_real_success(self, monkeypatch: pytest.MonkeyPatch) -> None:
		monkeypatch.delenv('NOTIFY_TRIGGERS', raising=False)
		manager = NotifyTriggerManager()

		result = manager.should_notify(
			has_success=True,
			has_failed=False,
			has_balance_changed=False,
			all_balance_changed=False,
			is_first_run=False,
			has_first_seen=False,
			all_already_checked_in=False,
		)

		assert result is True

	def test_distribution_defaults_match_runtime(self) -> None:
		defaults = 'failed,balance_changed,first_seen,success'
		repo_root = Path(__file__).resolve().parents[2]
		action = (repo_root / 'action.yml').read_text(encoding='utf-8')
		workflow = (repo_root / '.github/workflows/checkin.yml').read_text(encoding='utf-8')

		assert {trigger.value for trigger in NotifyTriggerManager.DEFAULT_TRIGGERS} == set(defaults.split(','))
		assert f'default: {defaults}' in action
		assert 'notify_triggers:' in workflow
		assert f"inputs.notify_triggers || vars.NOTIFY_TRIGGERS || '{defaults}'" in workflow

	@pytest.mark.parametrize(
		'triggers,has_success,has_failed,has_balance_changed,all_balance_changed,is_first_run,has_first_seen,expected',
		[
			# never 触发器（优先级最高）
			('never', True, True, True, True, True, True, False),
			# always 触发器
			('always', False, False, False, False, False, False, True),
			('always', True, True, True, True, True, True, True),
			# success 触发器
			('success', True, False, False, False, False, False, True),
			('success', False, False, False, False, False, False, False),
			# failed 触发器
			('failed', False, True, False, False, False, False, True),
			('failed', False, False, False, False, False, False, False),
			# balance_changed 触发器 - 首次运行但无实际余额变化
			('balance_changed', True, False, False, False, True, False, False),
			# balance_changed 触发器 - 任意账号余额变化即发送通知
			('balance_changed', True, False, True, False, False, False, True),
			# balance_changed 触发器 - 全部账号余额变化
			('balance_changed', True, False, True, True, False, False, True),
			# first_seen 触发器
			('first_seen', True, False, False, False, True, True, True),
			('first_seen', True, False, False, False, False, False, False),
			# balance_changed 触发器 - 余额未变化且非首次
			('balance_changed', True, False, False, False, False, False, False),
			# 多触发器组合（OR 关系）- 满足 success
			('success,failed', True, False, False, False, False, False, True),
			# 多触发器组合（OR 关系）- 满足 failed
			('success,failed', False, True, False, False, False, False, True),
		],
	)
	def test_decision_logic(
		self,
		monkeypatch: pytest.MonkeyPatch,
		triggers: str,
		has_success: bool,
		has_failed: bool,
		has_balance_changed: bool,
		all_balance_changed: bool,
		is_first_run: bool,
		has_first_seen: bool,
		expected: bool,
	) -> None:
		"""测试触发器决策逻辑（所有场景）"""
		monkeypatch.setenv('NOTIFY_TRIGGERS', triggers)
		manager = NotifyTriggerManager()

		result = manager.should_notify(
			has_success=has_success,
			has_failed=has_failed,
			has_balance_changed=has_balance_changed,
			all_balance_changed=all_balance_changed,
			is_first_run=is_first_run,
			has_first_seen=has_first_seen,
		)

		assert result is expected

	@pytest.mark.parametrize('all_already_checked_in', [False, True])
	@pytest.mark.parametrize(
		'triggers,notify_when_already_checked_in',
		[
			(None, False),
			('balance_changed', False),
			('success', False),
			('first_seen', False),
			('success,failed,balance_changed,first_seen', False),
			('always', True),
			('always,success,balance_changed', True),
			('never', False),
			('never,always', False),
			('never,always,success,balance_changed,first_seen', False),
		],
	)
	def test_already_checked_in_suppression_and_overrides(
		self,
		monkeypatch: pytest.MonkeyPatch,
		triggers: str | None,
		notify_when_already_checked_in: bool,
		all_already_checked_in: bool,
	) -> None:
		"""所有账号已签到时抑制普通成功通知，never 优先于 always 诊断覆盖。"""
		if triggers is None:
			monkeypatch.delenv('NOTIFY_TRIGGERS', raising=False)
		else:
			monkeypatch.setenv('NOTIFY_TRIGGERS', triggers)
		manager = NotifyTriggerManager()

		result = manager.should_notify(
			has_success=True,
			has_failed=False,
			has_balance_changed=True,
			all_balance_changed=False,
			is_first_run=False,
			has_first_seen=True,
			all_already_checked_in=all_already_checked_in,
		)

		expected = notify_when_already_checked_in if all_already_checked_in else 'never' not in (triggers or '')
		assert result is expected

	@pytest.mark.parametrize('is_first_run', [False, True])
	@pytest.mark.parametrize(
		'triggers,expected_reasons',
		[
			(None, ['今日所有账号已签到，跳过重复成功通知']),
			('success', ['今日所有账号已签到，跳过重复成功通知']),
			('failed', ['今日所有账号已签到，跳过重复成功通知']),
			('balance_changed', ['今日所有账号已签到，跳过重复成功通知']),
			('first_seen', ['今日所有账号已签到，跳过重复成功通知']),
			('success,failed,balance_changed,first_seen', ['今日所有账号已签到，跳过重复成功通知']),
			('never', ['配置了 never 触发器']),
			('never,always', ['配置了 never 触发器']),
		],
	)
	def test_already_checked_in_skip_reason(
		self,
		monkeypatch: pytest.MonkeyPatch,
		triggers: str | None,
		expected_reasons: list[str],
		is_first_run: bool,
	) -> None:
		"""去重原因固定且覆盖首次建档等普通原因，never 仍使用自身原因。"""
		if triggers is None:
			monkeypatch.delenv('NOTIFY_TRIGGERS', raising=False)
		else:
			monkeypatch.setenv('NOTIFY_TRIGGERS', triggers)
		manager = NotifyTriggerManager()

		reasons = manager.get_skip_reasons(
			has_success=True,
			has_failed=False,
			has_balance_changed=not is_first_run,
			all_balance_changed=not is_first_run,
			is_first_run=is_first_run,
			has_first_seen=is_first_run,
			all_already_checked_in=True,
		)

		assert reasons == expected_reasons

	def test_notify_reasons(self, monkeypatch: pytest.MonkeyPatch) -> None:
		"""测试通知原因生成"""
		monkeypatch.setenv('NOTIFY_TRIGGERS', 'success,failed,balance_changed')
		manager = NotifyTriggerManager()

		reasons = manager.get_notify_reasons(
			has_success=True,
			has_failed=True,
			has_balance_changed=True,
			all_balance_changed=True,
			is_first_run=False,
		)

		assert '账号成功' in reasons
		assert '账号失败' in reasons
		assert '账号额度变化' in reasons

	@pytest.mark.parametrize(
		'triggers,has_success,has_failed,has_balance_changed,all_balance_changed,is_first_run,expected_reasons',
		[
			('never', True, False, False, False, False, ['配置了 never 触发器']),
			('balance_changed', True, False, False, False, True, ['首次运行仅建立额度基线']),
			('balance_changed', True, False, False, False, False, ['未检测到账号额度变化']),
			('first_seen', True, False, False, False, False, ['未检测到新增账号']),
			('failed', True, False, False, False, False, ['未出现失败账号']),
			('success', False, False, False, False, False, ['未出现成功账号']),
			(
				'success,failed,balance_changed',
				True,
				False,
				False,
				False,
				False,
				['未出现失败账号', '未检测到账号额度变化'],
			),
		],
	)
	def test_skip_reasons(
		self,
		monkeypatch: pytest.MonkeyPatch,
		triggers: str,
		has_success: bool,
		has_failed: bool,
		has_balance_changed: bool,
		all_balance_changed: bool,
		is_first_run: bool,
		expected_reasons: list[str],
	) -> None:
		"""测试跳过通知的原因生成"""
		monkeypatch.setenv('NOTIFY_TRIGGERS', triggers)
		manager = NotifyTriggerManager()

		reasons = manager.get_skip_reasons(
			has_success=has_success,
			has_failed=has_failed,
			has_balance_changed=has_balance_changed,
			all_balance_changed=all_balance_changed,
			is_first_run=is_first_run,
		)

		assert reasons == expected_reasons

	def test_trigger_values(self, monkeypatch: pytest.MonkeyPatch) -> None:
		"""测试触发器值输出顺序稳定"""
		monkeypatch.setenv('NOTIFY_TRIGGERS', 'success,failed,balance_changed,first_seen')
		manager = NotifyTriggerManager()

		assert manager.get_trigger_values() == ['balance_changed', 'failed', 'success', 'first_seen']
