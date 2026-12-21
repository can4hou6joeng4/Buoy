import os

from notif.models.notify_trigger import NotifyTrigger
from tools.logger import logger


class NotifyTriggerManager:
	"""通知触发器管理器"""

	# 默认触发器：失败、任意余额变化、新增账号首次建立基线、任意成功签到
	DEFAULT_TRIGGERS = {
		NotifyTrigger.FAILED,
		NotifyTrigger.BALANCE_CHANGED,
		NotifyTrigger.FIRST_SEEN,
		NotifyTrigger.SUCCESS,
	}
	ENV_KEY = 'NOTIFY_TRIGGERS'

	def __init__(self):
		"""初始化通知触发器管理器"""
		self.triggers = self._parse_triggers()

	def should_notify(
		self,
		has_success: bool,
		has_failed: bool,
		has_balance_changed: bool,
		all_balance_changed: bool,
		is_first_run: bool,
		has_first_seen: bool = False,
		all_already_checked_in: bool = False,
	) -> bool:
		"""
		判断是否应该发送通知

		Args:
			has_success: 是否有成功的账号
			has_failed: 是否有失败的账号
			has_balance_changed: 是否有余额变化
			all_balance_changed: 是否所有账号都完成余额变化
			has_first_seen: 是否有新增账号首次建立余额基线
			is_first_run: 是否是首次运行（保留参数，供其他触发器扩展使用）
			all_already_checked_in: 所有账号均成功且确认今天已签到，跳过重复成功通知

		Returns:
			是否应该发送通知
		"""
		# never 优先级最高
		if NotifyTrigger.NEVER in self.triggers:
			return False

		# always 显式要求每次通知，可用于排查通知链路。
		if NotifyTrigger.ALWAYS in self.triggers:
			return True

		if all_already_checked_in:
			return False

		# 检查是否满足任一触发条件（OR 关系）
		if NotifyTrigger.BALANCE_CHANGED in self.triggers:
			if has_balance_changed:
				return True

		if NotifyTrigger.FIRST_SEEN in self.triggers and has_first_seen:
			return True

		if NotifyTrigger.FAILED in self.triggers and has_failed:
			return True

		if NotifyTrigger.SUCCESS in self.triggers and has_success:
			return True

		return False

	def get_notify_reasons(
		self,
		has_success: bool,
		has_failed: bool,
		has_balance_changed: bool,
		all_balance_changed: bool,
		is_first_run: bool,
		has_first_seen: bool = False,
	) -> list[str]:
		"""
		获取通知触发的原因列表

		Args:
			has_success: 是否有成功的账号
			has_failed: 是否有失败的账号
			has_balance_changed: 是否有余额变化
			all_balance_changed: 是否所有账号都完成余额变化
			has_first_seen: 是否有新增账号首次建立余额基线
			is_first_run: 是否是首次运行（保留参数，供其他触发器扩展使用）

		Returns:
			触发原因列表
		"""
		reasons = []

		if has_balance_changed and NotifyTrigger.BALANCE_CHANGED in self.triggers:
			reasons.append('账号额度变化')

		if has_first_seen and NotifyTrigger.FIRST_SEEN in self.triggers:
			reasons.append('新增账号首次建立额度基线')

		if has_failed and NotifyTrigger.FAILED in self.triggers:
			reasons.append('账号失败')

		if has_success and NotifyTrigger.SUCCESS in self.triggers:
			reasons.append('账号成功')

		return reasons

	def get_skip_reasons(
		self,
		has_success: bool,
		has_failed: bool,
		has_balance_changed: bool,
		all_balance_changed: bool,
		is_first_run: bool,
		has_first_seen: bool = False,
		all_already_checked_in: bool = False,
	) -> list[str]:
		"""
		获取未发送通知时的原因列表

		Args:
			has_success: 是否有成功的账号
			has_failed: 是否有失败的账号
			has_balance_changed: 是否有余额变化
			all_balance_changed: 是否所有账号都完成余额变化
			has_first_seen: 是否有新增账号首次建立余额基线
			is_first_run: 是否是首次运行
			all_already_checked_in: 所有账号均成功且确认今天已签到

		Returns:
			跳过通知的原因列表
		"""
		reasons = []

		if NotifyTrigger.NEVER in self.triggers:
			reasons.append('配置了 never 触发器')
			return reasons

		if all_already_checked_in and NotifyTrigger.ALWAYS not in self.triggers:
			return ['今日所有账号已签到，跳过重复成功通知']

		if NotifyTrigger.FAILED in self.triggers and not has_failed:
			reasons.append('未出现失败账号')

		if NotifyTrigger.SUCCESS in self.triggers and not has_success:
			reasons.append('未出现成功账号')

		if NotifyTrigger.BALANCE_CHANGED in self.triggers:
			if is_first_run:
				reasons.append('首次运行仅建立额度基线')
			elif not has_balance_changed:
				reasons.append('未检测到账号额度变化')

		if NotifyTrigger.FIRST_SEEN in self.triggers and not has_first_seen:
			reasons.append('未检测到新增账号')

		if not reasons:
			reasons.append('未命中任何通知触发条件')

		return reasons

	def get_trigger_values(self) -> list[str]:
		"""按固定顺序返回当前启用的触发器值"""
		return [trigger.value for trigger in NotifyTrigger if trigger in self.triggers]

	def _parse_triggers(self) -> set[NotifyTrigger]:
		"""
		解析通知触发器配置

		Returns:
			通知触发器集合
		"""
		env_value = os.getenv(self.ENV_KEY, '').strip()

		# 如果没有配置，使用默认值
		if not env_value:
			return self.DEFAULT_TRIGGERS.copy()

		# 解析逗号分隔的字符串
		trigger_strings = [s.strip().lower() for s in env_value.split(',') if s.strip()]

		# 如果解析后为空，使用默认值
		if not trigger_strings:
			return self.DEFAULT_TRIGGERS.copy()

		# 转换为枚举
		triggers = set()
		valid_values = {trigger.value for trigger in NotifyTrigger}

		for trigger_str in trigger_strings:
			if trigger_str in valid_values:
				# 找到对应的枚举值
				for trigger in NotifyTrigger:
					if trigger.value == trigger_str:
						triggers.add(trigger)
						break
			else:
				logger.warning(f'未知的通知触发器：{trigger_str}，将被忽略')

		# 如果解析后没有有效的触发器，使用默认值
		if not triggers:
			logger.warning('没有有效的通知触发器配置，使用默认值')
			return self.DEFAULT_TRIGGERS.copy()

		return triggers
