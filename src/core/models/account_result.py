from dataclasses import dataclass
from decimal import Decimal


@dataclass
class AccountResult:
	"""单个账号的处理结果"""

	# 账号名称
	name: str

	# 处理状态：success、failed、credential_expired（凭据失效，仍计为失败）
	# 或 upstream_fault（AnyRouter 服务端故障，不计为账号失败）
	status: str

	# 当前余额，成功时才有
	quota: float | None = None

	# 已使用余额，成功时才有
	used: float | None = None

	# 本次签到奖励（美元），仅真实签到成功时才有；已签到跳过时为 None
	checkin_awarded: float | None = None

	# 余额是否发生变化，None 表示获取余额失败无法判断，False 表示未变化或无历史数据
	balance_changed: bool | None = None

	# 是否为首次建立余额基线的新增账号
	first_seen: bool = False

	# 变动前余额（仅 balance_changed=True 时有值）
	prev_quota: float | None = None

	# 变动前已使用（仅 balance_changed=True 时有值）
	prev_used: float | None = None

	# 额度变化值（当前额度 - 变动前额度）
	quota_delta: float | None = None

	# 已使用变化值（当前已使用 - 变动前已使用）
	used_delta: float | None = None

	# 带正负号的额度变化展示值
	quota_delta_display: str | None = None

	# 带正负号的已使用变化展示值
	used_delta_display: str | None = None

	# 错误信息，失败时才有
	error: str | None = None

	@property
	def quota_display(self) -> str:
		"""当前额度的展示值，缺失与零额度分别处理。"""
		return f'${Decimal(str(self.quota)):.2f}' if self.quota is not None else '暂不可用'

	@property
	def used_display(self) -> str:
		"""已用额度的展示值，不混入本次消耗。"""
		return f'${Decimal(str(self.used)):.2f}' if self.used is not None else '暂不可用'

	@property
	def checkin_awarded_display(self) -> str:
		"""本次签到奖励的展示值；没有奖励时显示占位符。"""
		if self.checkin_awarded is None:
			return '—'
		return f'+${Decimal(str(self.checkin_awarded)):.2f}'
