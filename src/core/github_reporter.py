import os
from datetime import datetime

from core.models import AccountResult
from core.privacy_handler import PrivacyHandler
from tools.logger import logger


class GitHubReporter:
	"""GitHub Actions 报告生成器"""

	ENV_GITHUB_STEP_SUMMARY = 'GITHUB_STEP_SUMMARY'

	def __init__(self, privacy_handler: PrivacyHandler):
		"""
		初始化 GitHub 报告生成器

		Args:
			privacy_handler: 隐私保护处理器
		"""
		self.privacy_handler = privacy_handler

	def generate_summary(
		self,
		success_count: int,
		total_count: int,
		account_results: list[AccountResult],
		notify_sent: bool,
		notify_triggers: list[str],
		notify_reasons: list[str],
		upstream_fault_message: str | None = None,
		credential_fault_message: str | None = None,
	):
		"""
		生成 GitHub Actions Step Summary

		Args:
			success_count: 成功数量
			total_count: 总数量
			account_results: 账号结果列表
			notify_sent: 本次是否发送通知
			notify_triggers: 当前生效的通知触发器
			notify_reasons: 本次通知发送/跳过的原因
			upstream_fault_message: 上游服务故障描述，无故障时为 None
			credential_fault_message: 凭据失效描述，无凭据失效时为 None
		"""
		# 检查是否在 GitHub Actions 环境中运行
		summary_file = os.getenv(self.ENV_GITHUB_STEP_SUMMARY)
		if not summary_file:
			logger.debug('未检测到 GitHub Actions 环境，跳过 summary 生成', tag='Summary')
			return

		try:
			# 分组账号
			success_accounts = [acc for acc in account_results if acc.status == 'success']
			upstream_fault_accounts = [acc for acc in account_results if acc.status == 'upstream_fault']
			failed_accounts = [
				acc for acc in account_results
				if acc.status not in ('success', 'upstream_fault')
			]  # fmt: skip
			# 凭据失效是失败的子集，单独列出以便给出「去换 cookie」的处置指引
			credential_accounts = [acc for acc in failed_accounts if acc.status == 'credential_expired']

			failed_count = len(failed_accounts)
			upstream_fault_count = len(upstream_fault_accounts)
			has_success = len(success_accounts) > 0
			has_failed = failed_count > 0
			has_upstream_fault = upstream_fault_count > 0
			has_credential_fault = len(credential_accounts) > 0
			all_credentials_expired = has_credential_fault and len(credential_accounts) == len(account_results)
			all_success = not has_failed and not has_upstream_fault

			# 构建 markdown 字符串
			lines = []

			# 主标题
			lines.append('## 🎯 AnyRouter 签到任务完成')
			lines.append('')

			# 状态标题
			if all_success:
				lines.append('**✅ 所有账号全部签到成功！**')
			elif all_credentials_expired:
				lines.append('**🔑 所有账号凭据已失效，需要更新 cookie**')
			elif not has_success and has_upstream_fault and not has_failed:
				lines.append('**🚧 上游服务故障，本次未能签到（非账号问题）**')
			elif has_success and (has_failed or has_upstream_fault):
				lines.append('**⚠️ 部分账号签到成功**')
			else:
				lines.append('**❌ 所有账号签到失败**')

			lines.append('')

			# 详细信息
			lines.append('### **详细信息**')
			lines.append(f'- **执行时间**：{datetime.now().strftime("%Y-%m-%d %H:%M:%S")}')
			lines.append(f'- **成功比例**：{success_count}/{total_count}')
			lines.append(f'- **失败比例**：{failed_count}/{total_count}')
			if has_upstream_fault:
				lines.append(f'- **上游故障**：{upstream_fault_count}/{total_count}')
			if has_credential_fault:
				lines.append(f'- **凭据失效**：{len(credential_accounts)}/{total_count}')
			lines.append('')

			lines.append('### 通知决策')
			lines.append(f'- **触发器配置**：`{", ".join(notify_triggers)}`')
			lines.append(f'- **通知结果**：{"已发送" if notify_sent else "已跳过"}')
			if notify_reasons:
				lines.append(f'- **决策原因**：{"；".join(notify_reasons)}')
			lines.append('')

			# 上游服务故障
			if has_upstream_fault:
				lines.append('### 🚧 上游服务故障')
				if upstream_fault_message:
					lines.append(f'- **故障原因**：{upstream_fault_message}')
				lines.append(f'- **受影响账号**：{", ".join(acc.name for acc in upstream_fault_accounts)}')
				lines.append('')
				lines.append('> 这是 AnyRouter 服务端问题，不代表账号凭据失效，未计入失败数。')
				lines.append('')

			# 账号凭据失效
			if has_credential_fault:
				lines.append('### 🔑 账号凭据失效')
				if credential_fault_message:
					lines.append(f'- **失效原因**：{credential_fault_message}')
				lines.append(f'- **受影响账号**：{", ".join(acc.name for acc in credential_accounts)}')
				lines.append('')
				if all_credentials_expired:
					lines.append('> 全部账号同时失效，通常是登录会话到期或被服务端统一注销。')
				lines.append(
					'> 处置：重新登录获取新的访问令牌/登录 cookie 并更新配置，或补充 username/password 以自动刷新。'
				)
				lines.append('')

			# 成功账号表格
			if has_success:
				lines.append('### 成功账号')
				if self.privacy_handler.show_sensitive_info:
					# 显示详细余额信息
					lines.append('| 账号 | 剩余（$） | 已用（$） |')
					lines.append('| :----- | :---- | :---- |')
					for account in success_accounts:
						lines.append(f'|{account.name}|{account.quota}|{account.used}|')
				else:
					# 脱敏模式：只显示账号和状态
					lines.append('| 账号 | 状态 |')
					lines.append('| :----- | :---- |')
					for account in success_accounts:
						lines.append(f'|{account.name}|✅ 签到成功|')
				lines.append('')

			# 失败账号表格
			if has_failed:
				lines.append('### 失败账号')
				if self.privacy_handler.show_sensitive_info:
					# 显示详细错误信息
					lines.append('| 账号 | 错误原因 |')
					lines.append('| :----- | :----- |')
					for account in failed_accounts:
						error_msg = account.error if account.error else '未知错误'
						lines.append(f'|{account.name}|{error_msg}|')
				else:
					# 脱敏模式：只显示账号和简单错误提示
					lines.append('| 账号 | 状态 |')
					lines.append('| :----- | :----- |')
					for account in failed_accounts:
						status_text = '🔑 凭据失效' if account.status == 'credential_expired' else '❌ 签到失败'
						lines.append(f'|{account.name}|{status_text}|')

			# 拼接成最终字符串
			summary_content = '\n'.join(lines)

			# 写入 summary 文件
			with open(summary_file, 'a', encoding='utf-8') as f:
				f.write(summary_content)
				f.write('\n')

			logger.info('GitHub Actions Step Summary 生成成功', tag='Summary')

		except Exception as e:
			logger.warning(f'生成 GitHub Actions Step Summary 失败：{e}', tag='Summary')

	def generate_infrastructure_summary(
		self,
		reason: str,
		message: str,
		attempts: int,
		url: str,
		notify_sent: bool,
	):
		"""生成基础设施故障专用的 GitHub Actions Step Summary。"""
		summary_file = os.getenv(self.ENV_GITHUB_STEP_SUMMARY)
		if not summary_file:
			logger.debug('未检测到 GitHub Actions 环境，跳过基础设施 summary 生成', tag='Summary')
			return

		try:
			lines = [
				'## 🚧 AnyRouter 基础设施故障',
				'',
				'**❌ 未执行账号签到**',
				'',
				'### **详细信息**',
				f'- **执行时间**：{datetime.now().strftime("%Y-%m-%d %H:%M:%S")}',
				f'- **检查地址**：`{url}`',
				f'- **故障类型**：`{reason}`',
				f'- **故障原因**：{message}',
				f'- **重试次数**：{attempts}',
				f'- **通知结果**：{"已发送" if notify_sent else "已跳过"}',
				'',
				'> 这是域名解析、网络连接或登录页可用性问题，不代表账号凭据全部失效。',
			]

			with open(summary_file, 'a', encoding='utf-8') as f:
				f.write('\n'.join(lines))
				f.write('\n')

			logger.info('GitHub Actions 基础设施故障 Summary 生成成功', tag='Summary')
		except Exception as e:
			logger.warning(f'生成基础设施故障 Summary 失败：{e}', tag='Summary')
