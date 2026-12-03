import html
import re
from decimal import Decimal

from core.models import AccountResult


def escape_rich_markdown(value: str) -> str:
	"""将动态文本限制为单行，并转义 Rich Markdown 和内联 HTML。"""
	text = html.escape(' '.join(value.splitlines()), quote=False)
	return re.sub(r'([\\`*_{}\[\]()#+.!|~=$-])', r'\\\1', text)


def build_balance_table(accounts: list[AccountResult], total_quota: str, total_used: str) -> str:
	"""生成额度表格；本次有签到奖励时追加奖励列，美元符号转义避免被当作公式。"""
	awarded_accounts = [account for account in accounts if account.checkin_awarded is not None]
	has_award = bool(awarded_accounts)
	if has_award:
		lines = [
			'| 👤 账号 | 💵 签到前额度 | 📊 已用额度 | 🎁 签到奖励 |',
			'| :--- | ---: | ---: | ---: |',
		]
	else:
		lines = ['| 👤 账号 | 💵 目前额度 | 📊 已用额度 |', '| :--- | ---: | ---: |']

	for account in accounts:
		quota = account.quota_display.replace('$', r'\$')
		used = account.used_display.replace('$', r'\$')
		name = escape_rich_markdown(account.name)
		if has_award:
			awarded = account.checkin_awarded_display.replace('$', r'\$')
			lines.append(f'| {name} | {quota} | {used} | {awarded} |')
		else:
			lines.append(f'| {name} | {quota} | {used} |')

	total_quota = total_quota.replace('$', r'\$')
	total_used = total_used.replace('$', r'\$')
	if has_award:
		total_awarded = sum((Decimal(str(account.checkin_awarded)) for account in awarded_accounts), Decimal(0))
		total_awarded_display = f'+${total_awarded:.2f}'.replace('$', r'\$')
		lines.append(
			f'| **🧮 合计** | **{total_quota}** | **{total_used}** | **{total_awarded_display}** |'
		)
	else:
		lines.append(f'| **🧮 合计** | **{total_quota}** | **{total_used}** |')
	return '\n'.join(lines)
