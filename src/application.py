import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from core.balance_manager import BalanceManager
from core.checkin_service import CheckinService
from core.github_reporter import GitHubReporter
from core.models import AccountResult, NotificationData, NotificationStats
from core.privacy_handler import PrivacyHandler
from notif import NotificationKit, NotifyTrigger, NotifyTriggerManager
from tools.logger import logger


class Application:
	"""应用编排层，负责协调所有服务"""

	# 默认时区
	DEFAULT_TIMEZONE = 'Asia/Shanghai'

	# 默认时间戳格式
	DEFAULT_TIMESTAMP_FORMAT = '%Y-%m-%d %H:%M:%S'

	# 聚合「凭据集体失效」告警所需的最少账号数。
	# 单账号失效无从判断是自身 cookie 过期还是服务端统一注销，也没有重复行可折叠，
	# 仍走逐账号模板通知。
	MIN_ACCOUNTS_FOR_CREDENTIAL_AGGREGATION = 2

	@staticmethod
	def _format_signed_amount(amount: float) -> str:
		"""格式化带正负号的金额展示值"""
		text = str(amount)
		return text if text.startswith('-') else f'+{text}'

	def __init__(self):
		"""初始化应用及所有服务"""
		# 初始化各个功能模块
		self.checkin_service = CheckinService()
		self.privacy_handler = PrivacyHandler(
			PrivacyHandler.should_show_sensitive_info(),
			PrivacyHandler.should_show_account_names(),
		)
		self.balance_manager = BalanceManager(Path(CheckinService.Config.File.BALANCE_HASH_NAME))
		self.notify_trigger_manager = NotifyTriggerManager()
		self.notification_kit = NotificationKit()
		self.github_reporter = GitHubReporter(self.privacy_handler)
		self.has_prefix_account_configs = False
		self.disabled_accounts: list[dict[str, Any]] = []
		self._export_accounts: list[dict[str, Any]] | None = None

	@staticmethod
	def _get_account_delay_seconds() -> int:
		"""读取账号间隔配置；未配置或非法时按 0 处理，避免测试与本地运行无谓等待。"""
		value = os.getenv(CheckinService.Config.Env.ACCOUNT_DELAY_SECONDS, '0')
		try:
			return max(0, int(value))
		except (TypeError, ValueError):
			logger.warning(f'ACCOUNT_DELAY_SECONDS 配置无效（{value!r}），按 0 处理')
			return 0

	def _build_timestamp(self) -> tuple[str, str]:
		"""
		按配置的时区和格式生成执行时间戳

		Returns:
			tuple[str, str]: (格式化时间戳, 时区缩写)
		"""
		# 获取时区配置（处理空字符串的情况）
		timezone_name = os.getenv('TZ') or self.DEFAULT_TIMEZONE
		try:
			timezone = ZoneInfo(timezone_name)
		except Exception:
			# 如果时区无效，使用默认时区
			logger.warning(f'时区 {timezone_name} 无效，使用默认时区 {self.DEFAULT_TIMEZONE}')
			timezone = ZoneInfo(self.DEFAULT_TIMEZONE)

		# 获取时间戳格式配置（处理空字符串的情况）
		timestamp_format = os.getenv('TIMESTAMP_FORMAT') or self.DEFAULT_TIMESTAMP_FORMAT

		now = datetime.now(timezone)
		return now.strftime(timestamp_format), now.strftime('%Z')

	def _export_refreshed_accounts(self, accounts: list[dict[str, Any]]) -> bool:
		"""仅在凭据发生刷新时，把下一次运行所需配置写入受限临时文件。"""
		if self.checkin_service.updated_accounts_count == 0:
			return True

		target_value = os.getenv(CheckinService.Config.Env.REFRESHED_ACCOUNTS_FILE)
		if not target_value:
			logger.warning('账号凭据已刷新，但未配置持久化输出文件；仅本次运行生效', tag='凭据')
			return True
		if self.has_prefix_account_configs:
			logger.error(
				'检测到 ANYROUTER_ACCOUNT_* 配置；为避免旧覆盖值破坏新凭据，已阻止自动写回',
				tag='凭据',
			)
			return False

		target = Path(target_value)
		if not target.parent.is_dir():
			logger.error('刷新凭据导出目录不存在，无法持久化到 GitHub Actions', tag='凭据')
			return False

		# 隔离账号不参与签到，但写回时必须原样保留，避免从 Secret 中丢失。
		export_accounts = self._export_accounts if self._export_accounts is not None else accounts
		payload = json.dumps(export_accounts, ensure_ascii=False, separators=(',', ':'))
		flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0)

		try:
			fd = os.open(target, flags, 0o600)
			with os.fdopen(fd, 'w', encoding='utf-8') as output_file:
				output_file.write(payload)
				output_file.write('\n')
			os.chmod(target, 0o600)
		except OSError:
			logger.error('刷新凭据写入临时文件失败，无法持久化到 GitHub Actions', tag='凭据', exc_info=True)
			return False

		logger.info(
			f'已准备 {self.checkin_service.updated_accounts_count} 个更新账号的安全写回文件',
			tag='凭据',
		)
		return True

	async def run(self):
		"""执行签到流程"""
		logger.info(
			message='AnyRouter.top 多账号自动签到脚本启动（使用 Playwright）',
			tag='系统',
			show_timestamp=True,
		)

		# 加载账号配置
		accounts = self._load_accounts()
		if not accounts:
			logger.print_multiline([
				'',
				'🚀 配置完成后，请重新运行工作流即可自动签到！',
				'',
				'[INFO] 程序正常退出（等待配置完成）',
			])  # fmt: skip
			sys.exit(0)

		logger.info(f'找到 {len(accounts)} 个账号配置')

		# 加载余额 hash 字典
		last_balance_hash_dict = self.balance_manager.load_balance_hash()

		# 先检查 AnyRouter 登录页可达性，避免 DNS/站点故障被误报为所有账号失败
		infrastructure_result = await self.checkin_service.check_infrastructure()
		if not infrastructure_result.available:
			logger.error(
				message=f'基础设施故障：{infrastructure_result.message}',
				tag='基础设施',
			)
			timestamp, _ = self._build_timestamp()

			title = 'AnyRouter 基础设施故障'
			content = (
				f'⏰ 执行时间\n'
				f'{timestamp}\n\n'
				f'🚧 基础设施故障\n'
				f'服务：anyrouter.top\n'
				f'地址：{infrastructure_result.url}\n'
				f'类型：{infrastructure_result.reason}\n'
				f'原因：{infrastructure_result.message}\n'
				f'重试：{infrastructure_result.attempts}/3，每次间隔 60 秒\n\n'
				f'本次未执行账号签到，不代表账号凭据全部失效。'
			)
			notify_sent = await self.notification_kit.push_raw_message(title=title, content=content)
			self.github_reporter.generate_infrastructure_summary(
				reason=infrastructure_result.reason,
				message=infrastructure_result.message,
				attempts=infrastructure_result.attempts,
				url=infrastructure_result.url,
				notify_sent=notify_sent,
			)
			sys.exit(1)

		# 为每个账号执行签到
		success_count = 0
		already_checked_in_count = 0
		total_count = len(accounts)
		account_results: list[AccountResult] = []  # 所有账号的结果
		current_balance_hash_dict = {}  # 当前余额 hash 字典
		current_balances = {}  # 当前余额数据（仅内存中使用，用于显示）
		has_any_balance_changed = False  # 是否有任意账号余额变化
		has_any_failed = False  # 是否有任意账号失败（不含上游服务故障）
		has_any_first_seen = False  # 是否有新增账号首次建立余额基线
		upstream_fault_count = 0  # 因上游服务故障未能签到的账号数
		upstream_fault: CheckinService.UpstreamFault | None = None  # 首个上游服务故障详情
		credential_fault_count = 0  # 因凭据失效未能签到的账号数（属于失败的一部分）
		credential_fault_message: str | None = None  # 首个凭据失效详情

		for i, account in enumerate(accounts):
			try:
				success, user_info, account_upstream_fault = await self.checkin_service.check_in_account(account, i)
				api_user = account.get('api_user', '')
				# 日志使用脱敏名称，通知使用完整名称
				safe_account_name = self.privacy_handler.get_safe_account_name(account, i)
				full_account_name = self.privacy_handler.get_full_account_name(account, i)

				# 初始化结果变量
				quota = None
				used = None
				checkin_awarded = None
				balance_changed = None
				prev_quota = None
				prev_used = None
				quota_delta = None
				used_delta = None
				quota_delta_display = None
				used_delta_display = None
				first_seen = False
				error = None

				# 凭据失效是失败的一个子类：仍计入失败数，但可被聚合成单条可执行告警
				is_credential_fault = (
					not success
					and not account_upstream_fault
					and user_info is not None
					and user_info.get('reason') in CheckinService.Config.Authentication.FAILURE_REASONS
				)

				if success:
					success_count += 1
					if user_info is not None and user_info.get('checkin_already_done') is True:
						already_checked_in_count += 1
				elif account_upstream_fault:
					# AnyRouter 服务端故障，与账号凭据无关，不记为账号失败
					upstream_fault_count += 1
					if upstream_fault is None:
						upstream_fault = account_upstream_fault
					logger.warning(
						message='上游服务故障，不计入账号失败',
						tag='上游',
						account_name=safe_account_name,
					)
				else:
					# 记录有失败账号
					has_any_failed = True
					if is_credential_fault and user_info is not None:
						credential_fault_count += 1
						if credential_fault_message is None:
							credential_fault_message = user_info.get('error')
					logger.notify('失败，将发送通知', safe_account_name)

				# 收集余额数据和处理结果
				if user_info and user_info.get('success'):
					current_quota = user_info['quota']
					current_used = user_info['used_quota']
					# 签到响应中的 quota_awarded 是原始额度单位，通知统一使用美元
					raw_award = user_info.get('checkin_awarded')
					if isinstance(raw_award, (int, float)) and not isinstance(raw_award, bool):
						checkin_awarded = round(raw_award / 500000, 2)

					# 生成账号标识和余额 hash
					account_key = self.balance_manager.generate_account_key(api_user)
					current_balance_hash = self.balance_manager.generate_balance_hash(
						quota=current_quota,
						used=current_used,
					)
					current_balance_hash_dict[account_key] = {
						'hash': current_balance_hash,
						'quota': current_quota,
						'used': current_used,
					}

					# 保存余额数据（仅内存中，用于显示）
					current_balances[account_key] = {
						'quota': current_quota,
						'used': current_used,
					}

					# 判断余额是否变化
					if last_balance_hash_dict and account_key in last_balance_hash_dict:
						# 有历史数据，对比 hash
						last_data = last_balance_hash_dict[account_key]
						last_hash = last_data['hash']
						if current_balance_hash != last_hash:
							# 余额发生变化
							balance_changed = True
							has_any_balance_changed = True
							prev_quota = last_data.get('quota')
							prev_used = last_data.get('used')
							if prev_quota is not None:
								quota_delta = current_quota - prev_quota
								quota_delta_display = self._format_signed_amount(quota_delta)
							if prev_used is not None:
								used_delta = current_used - prev_used
								used_delta_display = self._format_signed_amount(used_delta)
							logger.notify('余额发生变化，纳入汇总判断', safe_account_name)
						else:
							# 余额未变化
							balance_changed = False
					else:
						# 无历史数据时仅记录当前余额，不视为变动通知
						balance_changed = False
						first_seen = True
						has_any_first_seen = True
						logger.notify('新增账号首次建立额度基线，纳入汇总判断', safe_account_name)

					# 设置余额信息
					quota = current_quota
					used = current_used

				elif user_info:
					# 获取余额失败，无法判断变化
					balance_changed = None
					error = user_info.get('error', '未知错误')

				# 上游故障没有账号级错误时，用故障描述兜底
				if account_upstream_fault and not error:
					error = account_upstream_fault.message

				if success:
					status = 'success'
				elif account_upstream_fault:
					status = 'upstream_fault'
				elif is_credential_fault:
					status = 'credential_expired'
				else:
					status = 'failed'

				# 一次性创建账号结果（通知使用完整名称）
				account_result = AccountResult(
					name=full_account_name,
					status=status,
					quota=quota,
					used=used,
					checkin_awarded=checkin_awarded,
					balance_changed=balance_changed,
					first_seen=first_seen,
					prev_quota=prev_quota,
					prev_used=prev_used,
					quota_delta=quota_delta,
					used_delta=used_delta,
					quota_delta_display=quota_delta_display,
					used_delta_display=used_delta_display,
					error=error,
				)

				# 所有账号都添加到结果列表
				account_results.append(account_result)

			except Exception as e:
				# 日志使用脱敏名称，通知使用完整名称
				safe_account_name = self.privacy_handler.get_safe_account_name(account, i)
				full_account_name = self.privacy_handler.get_full_account_name(account, i)
				logger.error(
					message=f'处理异常：{e}',
					account_name=safe_account_name,
					exc_info=True,
				)
				has_any_failed = True  # 异常也算失败

				# 创建失败的账号结果（通知使用完整名称）
				account_result = AccountResult(
					name=full_account_name,
					status='failed',
					balance_changed=None,
					error=f'异常: {str(e)[:50]}...',
				)
				account_results.append(account_result)

			# 账号之间留出间隔，降低触发阿里云 ESA 频率控制（RuleID 21888958）的概率。
			# WAF 已限流时后续账号不会发请求，无需继续等待。
			if i < total_count - 1 and not self.checkin_service.waf_blocked:
				account_delay = self._get_account_delay_seconds()
				if account_delay > 0:
					logger.info(f'等待 {account_delay} 秒后处理下一个账号（规避 WAF 频率控制）')
					await asyncio.sleep(account_delay)

		credentials_export_succeeded = self._export_refreshed_accounts(accounts)

		# 全部账号都因凭据失效而未签到：这是一次系统性事件（登录会话到期，
		# 或服务端统一注销），逐账号重复同一条错误没有信息量，聚合成一条可执行告警。
		all_credentials_expired = (
			total_count >= self.MIN_ACCOUNTS_FOR_CREDENTIAL_AGGREGATION
			and success_count == 0
			and upstream_fault_count == 0
			and credential_fault_count == total_count
		)

		# 成功提醒只在所有账号都完成额度变化时触发，失败提醒仍可单独触发
		all_balance_changed = (
			total_count > 0
			and success_count == total_count
			and len(account_results) == total_count
			and all(result.balance_changed is True for result in account_results)
		)

		# 由站点当天状态判断重复运行；所有账号均已签到时不再因余额变化重复通知。
		all_already_checked_in = (
			total_count > 0
			and already_checked_in_count == total_count
			and len(account_results) == total_count
			and all(result.status == 'success' for result in account_results)
		)

		# 判断是否需要发送通知
		is_first_run = last_balance_hash_dict is None
		need_notify = self.notify_trigger_manager.should_notify(
			has_success=success_count > 0,
			has_failed=has_any_failed,
			has_balance_changed=has_any_balance_changed,
			all_balance_changed=all_balance_changed,
			is_first_run=is_first_run,
			has_first_seen=has_any_first_seen,
			all_already_checked_in=all_already_checked_in,
		)
		trigger_values = self.notify_trigger_manager.get_trigger_values()
		decision_reasons = (
			self.notify_trigger_manager.get_notify_reasons(
				has_success=success_count > 0,
				has_failed=has_any_failed,
				has_balance_changed=has_any_balance_changed,
				all_balance_changed=all_balance_changed,
				is_first_run=is_first_run,
				has_first_seen=has_any_first_seen,
			)
			if need_notify
			else self.notify_trigger_manager.get_skip_reasons(
				has_success=success_count > 0,
				has_failed=has_any_failed,
				has_balance_changed=has_any_balance_changed,
				all_balance_changed=all_balance_changed,
				is_first_run=is_first_run,
				has_first_seen=has_any_first_seen,
				all_already_checked_in=all_already_checked_in,
			)
		)

		# 记录通知决策的原因
		if need_notify:
			if NotifyTrigger.ALWAYS in self.notify_trigger_manager.triggers:
				logger.notify('配置了 always 触发器，将发送通知')
			else:
				if decision_reasons:
					logger.notify(f'检测到 {" 和 ".join(decision_reasons)}，将发送通知')
				else:
					logger.notify('满足通知条件，将发送通知')
		else:
			if NotifyTrigger.NEVER in self.notify_trigger_manager.triggers:
				logger.info('配置了 never 触发器，跳过通知')
			else:
				logger.info(f'未满足通知触发条件（{"；".join(decision_reasons)}），跳过通知')

		# 保存当前余额 hash 字典
		if current_balance_hash_dict:
			self.balance_manager.save_balance_hash(current_balance_hash_dict)

		if need_notify and account_results:
			# 生成带时区的时间戳
			timestamp, timezone_abbr = self._build_timestamp()

			if all_credentials_expired:
				# 凭据集体失效：只发一条聚合告警，替代 N 条内容相同的逐账号失败通知
				await self._notify_credential_fault(
					detail=credential_fault_message,
					affected_count=credential_fault_count,
					total_count=total_count,
				)
			else:
				# 构建结构化通知数据（上游服务故障单独计数，不混入失败数）
				stats = NotificationStats(
					success_count=success_count,
					failed_count=total_count - success_count - upstream_fault_count,
					total_count=total_count,
					upstream_fault_count=upstream_fault_count,
				)

				notification_data = NotificationData(
					accounts=account_results,
					stats=stats,
					timestamp=timestamp,
					timezone=timezone_abbr,
					upstream_fault_message=upstream_fault.message if upstream_fault else None,
				)

				# 发送通知
				await self.notification_kit.push_message(notification_data)
				logger.notify('通知已发送')
		elif upstream_fault:
			# 模板通知未触发，但上游故障仍需单独告知一次
			await self._notify_upstream_fault(
				fault=upstream_fault,
				affected_count=upstream_fault_count,
				total_count=total_count,
			)
		elif not account_results:
			logger.info('没有账号数据，跳过通知')

		# 日志总结
		result_message = (
			f'最终结果：成功 {success_count}/{total_count}，'
			f'失败 {total_count - success_count - upstream_fault_count}/{total_count}'
		)
		if upstream_fault_count:
			result_message += f'，上游故障 {upstream_fault_count}/{total_count}'
		if credential_fault_count:
			result_message += f'（其中凭据失效 {credential_fault_count}/{total_count}）'
		logger.info(message=result_message, tag='结果')

		# 生成 GitHub Actions Step Summary
		# 为 summary 创建使用脱敏名称的结果列表
		summary_results: list[AccountResult] = []
		for i, result in enumerate(account_results):
			safe_name = self.privacy_handler.get_safe_account_name(accounts[i], i)
			summary_results.append(
				AccountResult(
					name=safe_name,
					status=result.status,
					quota=result.quota,
					used=result.used,
					checkin_awarded=result.checkin_awarded,
					first_seen=result.first_seen,
					error=result.error,
				)
			)

		self.github_reporter.generate_summary(
			success_count=success_count,
			total_count=total_count,
			account_results=summary_results,
			notify_sent=need_notify,
			notify_triggers=trigger_values,
			notify_reasons=decision_reasons,
			upstream_fault_message=upstream_fault.message if upstream_fault else None,
			credential_fault_message=credential_fault_message if credential_fault_count else None,
		)

		# 设置退出码：上游服务故障不是账号问题，不应让工作流变红
		if not credentials_export_succeeded:
			sys.exit(1)

		has_real_failure = (total_count - success_count - upstream_fault_count) > 0
		sys.exit(0 if success_count > 0 or not has_real_failure else 1)

	async def _notify_upstream_fault(
		self,
		fault: CheckinService.UpstreamFault,
		affected_count: int,
		total_count: int,
	) -> bool:
		"""
		发送上游服务故障通知

		模板通知未被触发（上游故障不算账号失败）时，仍需要单独告知一次故障原因，
		避免签到全线失败却毫无提示。

		Args:
			fault: 上游服务故障详情
			affected_count: 受影响的账号数
			total_count: 账号总数

		Returns:
			是否至少有一个通知处理器发送成功
		"""
		timestamp, _ = self._build_timestamp()

		title = 'AnyRouter 上游服务故障'
		content = (
			f'⏰ 执行时间\n'
			f'{timestamp}\n\n'
			f'🚧 上游服务故障\n'
			f'服务：anyrouter.top\n'
			f'类型：{fault.reason}\n'
			f'原因：{fault.message}\n'
			f'影响：{affected_count}/{total_count} 个账号本次未能签到\n\n'
			f'这是 AnyRouter 服务端问题，不代表账号凭据失效，本次不计为账号失败。'
		)

		sent = await self.notification_kit.push_raw_message(title=title, content=content)
		if sent:
			logger.notify('上游服务故障通知已发送')

		return sent

	async def _notify_credential_fault(
		self,
		detail: str | None,
		affected_count: int,
		total_count: int,
	) -> bool:
		"""
		发送凭据集体失效的聚合通知

		所有账号在同一次运行里认证失败时，逐账号推送 N 条相同的错误既刷屏又掩盖了
		「这是一次系统性失效」这个关键信息。这里用一条通知替代，并直接给出处置动作。

		Args:
			detail: 首个账号的凭据失效描述，无法取得时留空
			affected_count: 凭据失效的账号数
			total_count: 账号总数

		Returns:
			是否至少有一个通知处理器发送成功
		"""
		timestamp, _ = self._build_timestamp()

		title = 'AnyRouter 账号凭据集体失效'
		content = (
			f'⏰ 执行时间\n'
			f'{timestamp}\n\n'
			f'🔑 账号凭据集体失效\n'
			f'服务：anyrouter.top\n'
			f'影响：{affected_count}/{total_count} 个账号本次全部认证失败\n'
			f'原因：{detail or CheckinService.Config.Authentication.ACTION_HINT}\n\n'
			f'全部账号在同一次运行中失效，通常是登录会话到期或被服务端统一注销，'
			f'而不是某个账号单独出了问题。\n'
			f'处置：重新登录 anyrouter.top 获取新的访问令牌/登录 cookie 并更新配置；'
			f'或为账号补充 username/password，后续失效时可自动刷新。'
		)

		sent = await self.notification_kit.push_raw_message(title=title, content=content)
		if sent:
			logger.notify(f'{affected_count}/{total_count} 个账号凭据失效，已聚合为一条通知')

		return sent

	def _load_accounts(self) -> list[dict[str, Any]]:
		"""
		从环境变量加载多账号配置

		支持两种配置方式：
		1. ANYROUTER_ACCOUNTS: JSON 数组格式，包含多个账号
		2. ANYROUTER_ACCOUNT_*: 多个环境变量，每个包含单个账号的 JSON 对象

		两种方式可以同时使用：
		- 如果 ANYROUTER_ACCOUNTS 中的账号有 name 字段，会查找对应的 ANYROUTER_ACCOUNT_{name}
		  并用其中的字段覆盖原有配置
		- 未被匹配的 ANYROUTER_ACCOUNT_* 会作为新账号添加
		- 最后会去重和验证，无效的账号会被忽略
		"""
		# 1. 读取两个来源的配置
		accounts_from_array = self._load_accounts_from_array()
		prefix_configs = self._load_accounts_from_prefix()
		self.has_prefix_account_configs = bool(prefix_configs)

		# 2. 覆盖阶段：用 ANYROUTER_ACCOUNT_{name} 覆盖 ANYROUTER_ACCOUNTS 中的配置
		accounts = self._apply_prefix_overrides(accounts_from_array, prefix_configs)

		# 3. 合并阶段：将未被匹配的 prefix_configs 作为新账号添加
		for config in prefix_configs.values():
			accounts.append(config)

		# 未找到任何账号配置
		if not accounts:
			self._print_account_config_guide()
			return []

		# 4. 去重
		accounts = self._deduplicate_accounts(accounts)

		# 5. 验证并过滤无效账号
		accounts = self._filter_valid_accounts(accounts)

		# 6. 隔离被禁用的账号：不参与签到/登录，写回时原样保留
		self._export_accounts = accounts
		active_accounts, self.disabled_accounts = self._partition_disabled_accounts(accounts)
		for account in self.disabled_accounts:
			logger.info(f'账号 "{account.get("name", "未命名")}" 已隔离，本次不执行签到')
		return active_accounts

	@staticmethod
	def _disabled_account_names() -> set[str]:
		"""读取 ANYROUTER_DISABLED_ACCOUNTS（逗号分隔的账号 name）。"""
		value = os.getenv(CheckinService.Config.Env.DISABLED_ACCOUNTS, '')
		return {name.strip() for name in value.split(',') if name.strip()}

	def _partition_disabled_accounts(
		self, accounts: list[dict[str, Any]]
	) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
		"""按环境变量名单或账号 disabled=true 字段拆分活动/隔离账号。"""
		disabled_names = self._disabled_account_names()
		active: list[dict[str, Any]] = []
		disabled: list[dict[str, Any]] = []
		for account in accounts:
			if account.get('disabled') is True or account.get('name') in disabled_names:
				disabled.append(account)
			else:
				active.append(account)
		return active, disabled

	def _apply_prefix_overrides(
		self,
		accounts: list[dict[str, Any]],
		prefix_configs: dict[str, dict[str, Any]],
	) -> list[dict[str, Any]]:
		"""
		用 ANYROUTER_ACCOUNT_* 的配置覆盖 ANYROUTER_ACCOUNTS 中的对应账号

		匹配规则：检查环境变量后缀是否包含账号的 api_user 值

		Args:
		    accounts: 从 ANYROUTER_ACCOUNTS 加载的账号列表
		    prefix_configs: 从 ANYROUTER_ACCOUNT_* 加载的配置字典，匹配成功的会被移除

		Returns:
		    list[dict[str, Any]]: 覆盖后的账号列表
		"""
		result: list[dict[str, Any]] = []

		for account in accounts:
			api_user = account.get('api_user')
			if not api_user:
				# 没有 api_user 字段，无法匹配，直接添加
				result.append(account)
				continue

			# 查找后缀包含 api_user 的配置
			matched_key = None
			for suffix in prefix_configs:
				if api_user in suffix:
					matched_key = suffix
					break

			if matched_key:
				# 找到匹配，用 prefix 配置覆盖原有字段
				override_config = prefix_configs.pop(matched_key)
				merged_account = {**account, **override_config}
				result.append(merged_account)
				account_name = account.get('name', f'api_user={api_user}')
				logger.info(f'已使用 ANYROUTER_ACCOUNT_{matched_key} 覆盖账号 "{account_name}" 的配置')
			else:
				# 没有匹配，保持原样
				result.append(account)

		return result

	def _filter_valid_accounts(self, accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
		"""
		过滤无效账号，只保留有效的账号

		Args:
		    accounts: 账号列表

		Returns:
		    list[dict[str, Any]]: 有效的账号列表
		"""
		valid_accounts: list[dict[str, Any]] = []

		for i, account in enumerate(accounts):
			# 账号不是字典格式
			if not isinstance(account, dict):
				logger.error(f'账号 {i + 1} 配置格式不正确，已忽略')
				continue

			# 允许已有访问令牌/登录 cookie，或可用于自动刷新的 username/password。
			has_stored_credentials = bool(
				(account.get('access_token') or account.get('cookies')) and account.get('api_user')
			)
			has_login_credentials = bool(account.get('username') and account.get('password'))
			if not has_stored_credentials and not has_login_credentials:
				account_name = account.get('name', f'账号 {i + 1}')
				logger.error(f'"{account_name}" 需要 access_token/cookies + api_user 或 username/password，已忽略')
				continue

			# name 字段为空字符串
			if 'name' in account and not account['name']:
				logger.error(f'账号 {i + 1} 的名称字段不能为空，已忽略')
				continue

			valid_accounts.append(account)

		return valid_accounts

	def _load_accounts_from_array(self) -> list[dict[str, Any]]:
		"""从 ANYROUTER_ACCOUNTS 环境变量加载账号列表"""
		accounts_str = os.getenv(CheckinService.Config.Env.ACCOUNTS_KEY)
		if not accounts_str:
			return []

		try:
			accounts_data = json.loads(accounts_str)
		except json.JSONDecodeError as e:
			logger.error(
				message=f'ANYROUTER_ACCOUNTS 的 JSON 格式无效：{e}',
				exc_info=True,
			)
			return []
		except Exception as e:
			logger.error(
				message=f'ANYROUTER_ACCOUNTS 格式不正确：{e}',
				exc_info=True,
			)
			return []

		# 不是数组格式
		if not isinstance(accounts_data, list):
			logger.error('ANYROUTER_ACCOUNTS 必须使用数组格式 [{}]')
			return []

		return accounts_data

	def _load_accounts_from_prefix(self) -> dict[str, dict[str, Any]]:
		"""
		从 ANYROUTER_ACCOUNT_* 环境变量加载单个账号

		Returns:
		    dict[str, dict[str, Any]]: 后缀(大写) -> 账号配置 的字典
		"""
		accounts: dict[str, dict[str, Any]] = {}
		prefix = CheckinService.Config.Env.ACCOUNT_PREFIX

		# 扫描所有以 ANYROUTER_ACCOUNT_ 开头的环境变量
		for key, value in os.environ.items():
			if not key.startswith(prefix):
				continue

			# 获取环境变量后缀并转为大写（用于匹配）
			suffix = key[len(prefix) :].upper()

			try:
				account_data = json.loads(value)
			except json.JSONDecodeError as e:
				logger.error(
					message=f'{key} 的 JSON 格式无效：{e}',
					exc_info=True,
				)
				continue
			except Exception as e:
				logger.error(
					message=f'{key} 格式不正确：{e}',
					exc_info=True,
				)
				continue

			# 不是字典格式
			if not isinstance(account_data, dict):
				logger.error(f'{key} 必须使用对象格式 {{}}')
				continue

			accounts[suffix] = account_data

		return accounts

	def _deduplicate_accounts(self, accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
		"""
		对账号列表进行去重

		去重条件：name + cookies + api_user 完全一致
		"""
		seen: set[str] = set()
		unique_accounts: list[dict[str, Any]] = []

		for account in accounts:
			# 生成唯一标识
			key = self._generate_account_key(account)
			if key in seen:
				continue

			seen.add(key)
			unique_accounts.append(account)

		# 记录去重结果
		removed_count = len(accounts) - len(unique_accounts)
		if removed_count > 0:
			logger.info(f'去重后移除了 {removed_count} 个重复账号')

		return unique_accounts

	def _generate_account_key(self, account: dict[str, Any]) -> str:
		"""
		生成账号的唯一标识

		基于 name + cookies + api_user + access_token 生成
		"""
		name = account.get('name', '')
		cookies = account.get('cookies', '')
		api_user = account.get('api_user', '')
		username = account.get('username', '')
		access_token = account.get('access_token', '')

		# cookies 可能是字典，需要序列化为字符串
		if isinstance(cookies, dict):
			cookies = json.dumps(cookies, sort_keys=True)

		return f'{name}|{cookies}|{api_user}|{username}|{access_token}'

	def _print_account_config_guide(self):
		"""打印账号配置指南"""
		logger.print_banner('👋 欢迎使用 AnyRouter 自动签到工具！')
		logger.print_multiline([
			'',
			'❌ 检测到您还未配置账号信息',
			'',
			'📋 配置步骤：',
			'1. 进入 GitHub 仓库设置页面',
			'2. 点击 "Secrets and variables" > "Actions"',
			'3. 点击 "New repository secret"',
			'4. 使用以下任一方式配置账号：',
			'',
			f'📝 方式一：使用 {CheckinService.Config.Env.ACCOUNTS_KEY}（数组格式）',
			'[',
			'  {',
			'    "name": "账号1",',
			'    "username": "your_username",',
			'    "password": "your_password"',
			'  }',
			']',
			'',
			f'📝 方式二：使用 {CheckinService.Config.Env.ACCOUNT_PREFIX}* 前缀（单账号格式）',
			f'   例如：{CheckinService.Config.Env.ACCOUNT_PREFIX}ALICE',
			'{',
			'  "name": "Alice",',
			'  "cookies": {"new_api_refresh": "刷新 cookie", "new_api_has_session": "会话标记"},',
			'  "access_token": "访问令牌（可选）",',
			'  "api_user": "your_api_user"',
			'}',
			'',
			'💡 提示：',
			'- 两种方式可以同时使用，账号会自动合并',
			'- name 字段为账号显示名称（可选）',
			'- 可配置 access_token/cookies + api_user 直接签到',
			'- 或配置 username/password，在凭据缺失或失效时自动刷新',
		])  # fmt: skip
