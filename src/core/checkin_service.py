import asyncio
import json
import math
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from playwright.async_api import async_playwright

from core.privacy_handler import PrivacyHandler
from tools.logger import logger


class CheckinService:
	"""AnyRouter 签到服务"""

	REFRESH_COOKIE = 'new_api_refresh'
	SESSION_MARKER_COOKIE = 'new_api_has_session'
	SESSION_COOKIE_NAMES = (REFRESH_COOKIE, SESSION_MARKER_COOKIE)
	SESSION_LIMIT_MARKER = '会话上限'

	class Config:
		"""服务配置"""

		class URLs:
			"""URL 配置"""

			BASE = 'https://anyrouter.top'
			LOGIN = f'{BASE}/login'
			SIGN_IN = f'{BASE}/sign-in'
			PROFILE = f'{BASE}/profile'
			API_BASE = f'{BASE}/api'
			AUTH_LOGIN = f'{API_BASE}/user/login'
			AUTH_REFRESH = f'{API_BASE}/user/auth/refresh'
			SESSIONS_REVOKE_OTHERS = f'{API_BASE}/user/sessions/revoke-others'
			USER_INFO = f'{API_BASE}/user/self'
			CHECKIN = f'{API_BASE}/user/checkin'
			CONSOLE = f'{BASE}/console'

		class Env:
			"""环境变量配置"""

			ACCOUNTS_KEY = 'ANYROUTER_ACCOUNTS'
			ACCOUNT_PREFIX = 'ANYROUTER_ACCOUNT_'
			DISABLED_ACCOUNTS = 'ANYROUTER_DISABLED_ACCOUNTS'
			SHOW_SENSITIVE_INFO = 'SHOW_SENSITIVE_INFO'
			SHOW_ACCOUNT_NAMES = 'SHOW_ACCOUNT_NAMES'
			REPO_VISIBILITY = 'REPO_VISIBILITY'
			ACTIONS_RUNNER_DEBUG = 'ACTIONS_RUNNER_DEBUG'
			GITHUB_STEP_SUMMARY = 'GITHUB_STEP_SUMMARY'
			REFRESHED_ACCOUNTS_FILE = 'ANYROUTER_REFRESHED_ACCOUNTS_FILE'
			ACCOUNT_DELAY_SECONDS = 'ACCOUNT_DELAY_SECONDS'
			BROWSER_CHECKIN_ENABLED = 'BROWSER_CHECKIN_ENABLED'
			CI = 'CI'
			GITHUB_ACTIONS = 'GITHUB_ACTIONS'

		class File:
			"""文件配置"""

			BALANCE_HASH_NAME = 'balance_hash.txt'

		class Browser:
			"""浏览器配置"""

			USER_AGENT_PARTS = [
				'Mozilla/5.0',
				'(Windows NT 10.0; Win64; x64)',
				'AppleWebKit/537.36',
				'(KHTML, like Gecko)',
				'Chrome/138.0.0.0',
				'Safari/537.36',
			]
			ARGS = [
				'--disable-blink-features=AutomationControlled',
				'--disable-dev-shm-usage',
				'--disable-web-security',
				'--disable-features=VizDisplayCompositor',
				'--no-sandbox',
			]
			# 页面上下文 fetch 的超时，避免 WAF 挑战或网络挂起时无限等待
			FETCH_TIMEOUT_MS = 30000
			# 等待 ESA 挑战脚本写入 WAF cookies 的最长时间
			WAF_COOKIE_WAIT_MS = 30000

		class WAF:
			"""WAF 配置"""

			COOKIE_NAMES = ['acw_tc', 'cdn_sec_tc', 'acw_sc__v2']

			# 阿里云 ESA 频率控制页面特征。命中后必须停止后续请求，
			# 继续重试只会延长封禁，且不能据此判定账号凭据失效。
			BLOCK_MARKERS = (
				'denied by',
				'http_ratelimit',
				'ruleid',
				'performance & security by',
				'edge-security-acceleration',
				'sorry, you have been blocked',
			)

			# 阿里云 ESA 的 JS 挑战页也可能以 HTTP 200 返回。此时请求同样
			# 没有到达业务接口，不能据此判定账号或密码错误。
			CHALLENGE_MARKERS = (
				'acw_sc__v2',
				'arg1=',
			)

			# 浏览器加载登录页失败时，只有 TLS/超时/网络类错误归为上游故障；
			# Playwright 启动失败等本地问题仍按普通失败处理，让工作流变红。
			BROWSER_UPSTREAM_MARKERS = (
				'err_ssl',
				'ssl_error',
				'ssl_version',
				'tls',
				'handshake',
				'timeout',
				'net::err_',
				'err_connection',
				'econnreset',
				'execution context was destroyed',
			)

		class Checkin:
			"""签到响应识别配置"""

			# 重复签到时服务端仍会返回业务错误，但这一天已经签到成功，
			# 对自动化而言应视为幂等成功，而不是账号失败。
			ALREADY_CHECKED_IN_MARKERS = (
				'今日已签到',
				'今天已签到',
				'已经签到',
				'已签到',
				'重复签到',
				'already checked',
				'already signed',
				'no reward',
			)

			# 站点关闭签到时不应继续提交签到请求；这类文案需要与普通业务失败区分。
			INACTIVE_MARKERS = (
				'未开启签到',
				'签到未开启',
				'签到功能未开启',
				'签到未开放',
				'not support checkin',
				'checkin not supported',
				'checkin is disabled',
			)

			# 业务层限流与 ESA WAF 限流同属上游问题：继续逐账号重试只会延长封禁。
			RATE_LIMIT_MARKERS = (
				'请求次数过多',
				'请求过多',
				'请求过于频繁',
				'限流',
				'too many requests',
				'rate limit',
				'rate_limit',
			)

		class Retry:
			"""瞬时故障重试配置"""

			# 签到请求最大尝试次数（含首次）
			CHECKIN_MAX_ATTEMPTS = 3

			# WAF cookies 最大尝试次数（含首次），浏览器启动开销大，次数更保守
			WAF_MAX_ATTEMPTS = 2

			# 每次重试前的等待秒数
			DELAY_SECONDS = 5

		class Upstream:
			"""上游服务故障识别配置"""

			# 签到接口返回 HTTP 200，但响应体里携带的服务端错误特征
			# 命中任意一项即判定为 AnyRouter 服务端故障，而非账号问题
			ERROR_MARKERS = (
				'lock_write_growth',
				'hy000',
				'mysql server',
				'read-only',
				'read only',
				'database is locked',
				'too many connections',
				'deadlock found',
				'bad gateway',
				'service unavailable',
				'gateway timeout',
			)

		class Authentication:
			"""用于识别 session 失效的服务端错误文案。"""

			ERROR_MARKERS = (
				'unauthorized',
				'authentication failed',
				'invalid user',
				'user not found',
				'not logged in',
				'未登录',
				'请先登录',
				'登录已过期',
				'登录状态无效',
				'用户不存在',
				'无效的用户',
			)

			# 凭据失效后需要执行的动作。裸 `HTTP 401` 不告诉任何人下一步该做什么，
			# 通知和 summary 里必须带上这句，才能从"签到失败"直接指向"重新登录"。
			ACTION_HINT = '需重新登录 anyrouter.top 获取新的访问令牌/登录 cookie，或为账号配置 username/password 自动刷新'

			# 判定为凭据失效的稳定原因，供上层聚合告警使用
			FAILURE_REASONS = ('authentication_failed', 'credential_refresh_failed')

	@dataclass(frozen=True)
	class UpstreamFault:
		"""上游服务故障（AnyRouter 服务端问题，不应记为账号失败）"""

		# 稳定的机器可读原因，如 upstream_database_error、upstream_server_error
		reason: str

		# 供日志、通知和 summary 使用的可读描述
		message: str

	@dataclass(frozen=True)
	class InfrastructureCheckResult:
		"""AnyRouter 基础设施预检结果"""

		available: bool
		reason: str
		message: str
		attempts: int
		url: str = 'https://anyrouter.top/login'

	@dataclass(frozen=True)
	class CheckinStatus:
		"""GET /api/user/checkin 的预检结论"""

		# proceed / already_done / inactive / waf / authentication_failed / upstream_fault
		action: str
		message: str = ''
		fault: Any = None

	def __init__(self):
		self.refreshed_credentials_count = 0
		self.updated_accounts_count = 0
		self._updated_account_ids: set[int] = set()
		self._waf_cookies_cache: dict[str, str] | None = None
		self._waf_blocked = False
		self._last_waf_error: str | None = None
		self._browser_mode = False

	def _mark_account_updated(self, account_info: dict[str, Any]) -> None:
		"""同一账号在一次运行内可能同时更新凭据和名称，只计数一次。"""
		account_identity = id(account_info)
		if account_identity in self._updated_account_ids:
			return
		self._updated_account_ids.add(account_identity)
		self.updated_accounts_count += 1

	@property
	def waf_blocked(self) -> bool:
		"""本次运行是否已触发 WAF 限流（后续账号应跳过网络请求）。"""
		return self._waf_blocked

	@property
	def browser_mode(self) -> bool:
		"""本次运行是否已切换到浏览器完整流程。"""
		return self._browser_mode

	async def check_infrastructure(
		self,
		max_attempts: int = 3,
		delay_seconds: int = 60,
	) -> InfrastructureCheckResult:
		"""检查 AnyRouter 登录页可用性，避免基础设施故障被记为账号失败。"""
		last_result = self.InfrastructureCheckResult(
			available=False,
			reason='not_checked',
			message='AnyRouter infrastructure has not been checked',
			attempts=0,
			url=self.Config.URLs.LOGIN,
		)

		for attempt in range(1, max_attempts + 1):
			last_result = await self._check_login_page_once(attempt=attempt)
			if last_result.available:
				return last_result

			if attempt < max_attempts:
				logger.warning(
					f'基础设施预检失败（{last_result.message}），{delay_seconds} 秒后重试 {attempt + 1}/{max_attempts}',
					tag='基础设施',
				)
				await asyncio.sleep(delay_seconds)

		return last_result

	async def _check_login_page_once(self, attempt: int) -> InfrastructureCheckResult:
		"""执行一次 AnyRouter 登录页可达性探测。"""
		try:
			async with httpx.AsyncClient(http2=True, timeout=30.0, follow_redirects=False) as client:
				response = await client.get(
					url=self.Config.URLs.LOGIN,
					headers={'User-Agent': ' '.join(self.Config.Browser.USER_AGENT_PARTS)},
				)

			if response.status_code >= 500:
				return self.InfrastructureCheckResult(
					available=False,
					reason='server_error',
					message=f'AnyRouter login page returned HTTP {response.status_code}',
					attempts=attempt,
					url=self.Config.URLs.LOGIN,
				)

			return self.InfrastructureCheckResult(
				available=True,
				reason='available',
				message='AnyRouter login page is reachable',
				attempts=attempt,
				url=self.Config.URLs.LOGIN,
			)

		except Exception as exc:
			reason, message = self._classify_infrastructure_error(exc)
			return self.InfrastructureCheckResult(
				available=False,
				reason=reason,
				message=message,
				attempts=attempt,
				url=self.Config.URLs.LOGIN,
			)

	def _classify_infrastructure_error(self, exc: Exception) -> tuple[str, str]:
		"""将登录页可达性异常分类为稳定的通知和 summary 字段。"""
		error_text = str(exc)
		lowered = error_text.lower()

		dns_markers = (
			'err_name_not_resolved',
			'name or service not known',
			'nodename nor servname',
			'temporary failure in name resolution',
			'getaddrinfo failed',
			'name does not resolve',
		)
		if isinstance(exc, httpx.ConnectError) and any(marker in lowered for marker in dns_markers):
			return 'dns_resolution_failed', f'DNS resolution failed for {self.Config.URLs.LOGIN}: {error_text}'

		if isinstance(exc, httpx.TimeoutException):
			return 'timeout', f'Timed out reaching {self.Config.URLs.LOGIN}: {error_text}'

		if isinstance(exc, httpx.ConnectError):
			return 'connection_failed', f'Connection failed for {self.Config.URLs.LOGIN}: {error_text}'

		return 'unknown_infrastructure_error', f'Infrastructure check failed for {self.Config.URLs.LOGIN}: {error_text}'

	def _detect_upstream_fault(self, error_msg: str) -> UpstreamFault | None:
		"""
		判断签到接口的业务错误是否来自 AnyRouter 服务端

		签到接口在服务端数据库只读、网关异常时仍会返回 HTTP 200，
		把原始错误透传在响应体里。这类错误与账号凭据无关，不应记为账号失败。

		Args:
		    error_msg: 签到响应中的错误文案

		Returns:
		    UpstreamFault | None: 命中上游故障特征时返回故障详情，否则返回 None
		"""
		lowered = error_msg.lower()
		if any(marker in lowered for marker in self.Config.Upstream.ERROR_MARKERS):
			return self.UpstreamFault(
				reason='upstream_database_error',
				message=error_msg,
			)

		return None

	async def check_in_account(
		self,
		account_info: dict[str, Any],
		account_index: int,
	) -> tuple[bool, dict[str, Any] | None, UpstreamFault | None]:
		"""
		为单个账号执行签到操作

		Args:
		    account_info: 账号配置信息
		    account_index: 账号索引

		Returns:
		    tuple[bool, dict[str, Any] | None, UpstreamFault | None]:
		        (是否签到成功, 用户信息, 上游服务故障；无上游故障时为 None)
		"""
		privacy_handler = PrivacyHandler(
			PrivacyHandler.should_show_sensitive_info(),
			PrivacyHandler.should_show_account_names(),
		)
		account_name = privacy_handler.get_safe_account_name(account_info, account_index)
		logger.processing(f'开始处理 {account_name}')

		if self._waf_blocked:
			fault = self._build_waf_fault()
			logger.warning('WAF 已限流，跳过该账号以避免延长封禁', account_name=account_name)
			return False, None, fault

		user_cookies = self._parse_cookies(account_info.get('cookies', {}))
		has_login_credentials = bool(account_info.get('username') and account_info.get('password'))
		has_refresh_cookie = bool(user_cookies.get(self.REFRESH_COOKIE))
		access_token = self._get_valid_access_token(account_info)
		has_stored_auth = bool(access_token or user_cookies)

		if not has_stored_auth and not has_login_credentials and not has_refresh_cookie:
			logger.error('缺少有效的访问令牌/登录 cookie，且未配置 username/password', account_name=account_name)
			return False, None, None

		# WAF 已把接口路径拦住时，后续账号直接使用完整浏览器会话，
		# 避免继续用 httpx 请求延长封禁，也避免提前跳过剩余账号。
		if self._browser_mode and self._can_use_browser_fallback(account_info):
			logger.processing('使用浏览器完整流程处理账号...', account_name)
			return await self._check_in_with_browser(account_info, account_name, privacy_handler)

		# 步骤1：获取 WAF cookies
		waf_cookies = await self._get_waf_cookies_with_playwright(account_name)
		if not waf_cookies:
			detail = (self._last_waf_error or '').strip()
			lowered = detail.lower()
			if any(marker in lowered for marker in self.Config.WAF.BROWSER_UPSTREAM_MARKERS):
				# 浏览器连登录页都无法加载时，后续账号大概率同样失败；
				# 记录为上游故障并熔断，避免重复启动浏览器、延长边缘封禁。
				self._waf_blocked = True
				self._waf_cookies_cache = None
				fault = self.UpstreamFault(
					reason='waf_cookie_unavailable',
					message=(
						f'无法获取 WAF cookies：浏览器加载登录页失败（{detail[:80]}），'
						'已暂停本次运行的后续请求'
					),
				)
				logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
				return False, None, fault

			# Playwright 启动失败、cookie 不完整等本地问题按普通失败处理，
			# 保留工作流失败状态，避免把本地环境问题误报为 AnyRouter 上游故障。
			error = f'无法获取 WAF cookies：浏览器加载登录页失败（{detail[:80] or "未知错误"}）'
			logger.error(error, account_name=account_name)
			return False, {'success': False, 'error': error, 'reason': 'browser_error'}, None

		# 步骤2：使用 httpx 进行 API 请求
		async with httpx.AsyncClient(http2=True, timeout=30.0) as client:
			try:
				# 合并 WAF cookies 和仍可能有效的用户 cookies
				all_cookies = {**waf_cookies, **user_cookies}
				client.cookies.update(all_cookies)
				# 旧 session cookie 已失效，避免与新会话/Bearer 同时发送
				self._purge_stale_cookies(client)

				headers = self._build_api_headers(access_token)
				user_info = None
				# 访问令牌缺失/过期但持有 HttpOnly 登录会话时，直接静默刷新，
				# 省掉一次注定 401 的请求，减少触发 WAF 频率控制的机会。
				needs_refresh = not has_stored_auth or (not access_token and has_refresh_cookie)

				if not needs_refresh:
					user_info = await self._get_user_info(
						client=client,
						headers=headers,
						privacy_handler=privacy_handler,
					)
					if user_info.get('reason') == 'waf_rate_limited':
						return await self._try_browser_fallback(
							account_info,
							account_name,
							privacy_handler,
							None,
							self._build_waf_fault(),
						)
					needs_refresh = user_info.get('reason') == 'authentication_failed'

				if needs_refresh:
					if not has_login_credentials and not has_refresh_cookie:
						logger.warning(
							(user_info or {}).get('error') or self._build_credential_error('凭据缺失'),
							account_name=account_name,
						)
						return False, user_info, None

					logger.warning('检测到账号凭据缺失或已失效，尝试自动刷新', account_name=account_name)
					refresh_error, refresh_fault = await self._refresh_account_credentials(
						client=client,
						account_info=account_info,
					)
					if refresh_fault:
						return await self._try_browser_fallback(
							account_info,
							account_name,
							privacy_handler,
							user_info,
							refresh_fault,
						)
					if refresh_error:
						logger.error(refresh_error, account_name=account_name)
						if self.SESSION_LIMIT_MARKER in refresh_error:
							return False, {'success': False, 'error': refresh_error, 'reason': 'session_limit'}, None
						return await self._try_browser_fallback(
							account_info,
							account_name,
							privacy_handler,
							{'success': False, 'error': refresh_error, 'reason': 'credential_refresh_failed'},
							None,
						)

					access_token = self._get_valid_access_token(account_info)
					# 登录响应可能只覆盖部分 cookie，旧 session 仍留在当前 client 中
					self._purge_stale_cookies(client)
					headers = self._build_api_headers(access_token)
					user_info = await self._get_user_info(
						client=client,
						headers=headers,
						privacy_handler=privacy_handler,
					)
					if user_info.get('reason') == 'waf_rate_limited':
						return await self._try_browser_fallback(
							account_info,
							account_name,
							privacy_handler,
							None,
							self._build_waf_fault(),
						)

				if user_info and user_info.get('success'):
					resolved_name = user_info.get('account_name')
					if resolved_name and account_info.get('name') != resolved_name:
						account_info['name'] = resolved_name
						self._mark_account_updated(account_info)
					account_name = privacy_handler.get_safe_account_name(account_info, account_index)
					logger.info(user_info['display'], account_name)
				elif user_info:
					logger.warning(user_info.get('error', '未知错误'), account_name)
					return await self._try_browser_fallback(
						account_info,
						account_name,
						privacy_handler,
						user_info,
						None,
					)

				logger.debug(
					message='执行签到',
					tag='网络',
					account_name=account_name,
				)

				# 新版签到接口无请求体，仅在同源请求头基础上携带 Bearer 令牌
				checkin_headers = headers.copy()
				checkin_headers.update({
					'X-Requested-With': 'XMLHttpRequest',
					'Referer': self.Config.URLs.PROFILE,
				})  # fmt: skip

				# 同一天可能多次触发工作流。先读取当天签到状态，已签到时不再重复 POST，
				# 可显著减少签到接口的请求次数；状态不明确时继续原 POST 流程。
				preflight = await self._preflight_checkin_status(client, checkin_headers, account_name)
				if preflight.action == 'already_done':
					logger.info('今日已签到，跳过重复签到请求', account_name=account_name)
					if user_info is not None:
						user_info['checkin_already_done'] = True
					return True, user_info, None
				if preflight.action == 'inactive':
					logger.warning(preflight.message or '站点当前未开放签到', account_name=account_name)
					if user_info is not None:
						user_info['checkin_inactive'] = True
					return False, user_info, None
				if preflight.action == 'waf':
					return await self._try_browser_fallback(
						account_info,
						account_name,
						privacy_handler,
						user_info,
						preflight.fault,
					)
				if preflight.action == 'authentication_failed':
					return await self._try_browser_fallback(
						account_info,
						account_name,
						privacy_handler,
						{'success': False, 'error': preflight.message, 'reason': 'authentication_failed'},
						None,
					)
				if preflight.action == 'upstream_fault':
					return False, user_info, preflight.fault

				response = await self._post_checkin_with_retry(
					client=client,
					headers=checkin_headers,
					account_name=account_name,
				)

				logger.debug(
					message=f'响应状态码 {response.status_code}',
					tag='响应',
					account_name=account_name,
				)

				# WAF 频率控制返回 HTML 403，与账号凭据无关，且必须停止后续请求
				if self._is_waf_block_response(response):
					fault = self._mark_waf_blocked(f'HTTP {response.status_code}')
					logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
					return await self._try_browser_fallback(
						account_info,
						account_name,
						privacy_handler,
						user_info,
						fault,
					)

				# 签到接口 5xx 属于服务端故障，与账号凭据无关
				if response.status_code >= 500:
					fault = self.UpstreamFault(
						reason='upstream_server_error',
						message=f'签到接口返回 HTTP {response.status_code}',
					)
					logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
					return False, user_info, fault

				# HTTP 请求失败。401/403 可能是登录会话在签到前失效，
				# 允许浏览器兜底重新登录后再试一次。
				if response.status_code != 200:
					logger.error(f'签到失败 - HTTP {response.status_code}', account_name)
					if response.status_code in (401, 403):
						return await self._try_browser_fallback(
							account_info,
							account_name,
							privacy_handler,
							{
								'success': False,
								'error': self._build_credential_error(f'HTTP {response.status_code}'),
								'reason': 'authentication_failed',
							},
							None,
						)
					return False, user_info, None

				# 处理响应结果
				try:
					result = response.json()
				except json.JSONDecodeError:
					if self._is_waf_block_response(response):
						fault = self._mark_waf_blocked(f'HTTP {response.status_code}')
						logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
						return await self._try_browser_fallback(
							account_info,
							account_name,
							privacy_handler,
							user_info,
							fault,
						)

					# 如果不是 JSON 响应，检查是否包含成功标识
					if 'success' in self._read_response_text(response).lower():
						logger.success('签到成功!', account_name)
						return await self._refresh_balance_after_checkin(
							(True, user_info, None),
							account_name,
							lambda: self._get_user_info(
								client=client,
								headers=headers,
								privacy_handler=privacy_handler,
							),
						)

					# 签到失败
					logger.error('签到失败 - 无效响应格式', account_name)
					return False, user_info, None

				return await self._refresh_balance_after_checkin(
					self._handle_checkin_result(result, user_info, account_name),
					account_name,
					lambda: self._get_user_info(
						client=client,
						headers=headers,
						privacy_handler=privacy_handler,
					),
				)

			except (httpx.TimeoutException, httpx.RequestError) as e:
				logger.error(
					message=f'签到请求网络异常 - {str(e)[:50]}...',
					account_name=account_name,
					exc_info=True,
				)
				return await self._try_browser_fallback(
					account_info,
					account_name,
					privacy_handler,
					{'success': False, 'error': f'签到请求网络异常：{type(e).__name__}', 'reason': 'network_error'},
					None,
				)

			except Exception as e:
				logger.error(
					message=f'签到过程中发生错误 - {str(e)[:50]}...',
					account_name=account_name,
					exc_info=True,
				)
				return False, None, None

	def _handle_checkin_result(
		self,
		result: Any,
		user_info: dict[str, Any] | None,
		account_name: str,
	) -> tuple[bool, dict[str, Any] | None, UpstreamFault | None]:
		"""解析新版 `/api/user/checkin` 响应，并区分成功、幂等重复与上游故障。"""
		if not isinstance(result, dict):
			logger.error('签到失败 - 响应格式异常', account_name)
			return False, user_info, None

		if result.get('success') is True or result.get('ret') == 1 or result.get('code') == 0:
			# 现代协议的成功响应必须带有可验证的奖励/日期字段；字段存在但异常时
			# 不能向通知层报告一个未经确认的签到结果。老版 ret/code 响应保持原样。
			if result.get('success') is True:
				validation_error = self._validate_checkin_success(result)
				if validation_error:
					logger.error(f'签到结果无法验证 - {validation_error}', account_name)
					if user_info is not None:
						user_info['checkin_unverified'] = True
					return False, user_info, None

			awarded = self._extract_awarded_quota(result)
			if awarded is not None:
				if user_info is not None:
					user_info['checkin_awarded'] = awarded
				logger.success(f'签到成功，获得额度 ${awarded / 500000:.2f}', account_name)
			else:
				logger.success('签到成功!', account_name)
			return True, user_info, None

		error_msg = str(result.get('message') or result.get('msg') or '未知错误')

		# 重复签到说明当天额度已经到账，自动化应幂等成功
		lowered = error_msg.lower()
		if any(marker in lowered for marker in self.Config.Checkin.ALREADY_CHECKED_IN_MARKERS):
			logger.info(f'今日已签到，按成功处理 - {error_msg}', account_name)
			if user_info is not None:
				user_info['checkin_already_done'] = True
			return True, user_info, None

		# 站点主动关闭签到时继续 POST 没有意义，也不应触发浏览器兜底。
		if any(marker in lowered for marker in self.Config.Checkin.INACTIVE_MARKERS):
			logger.warning(f'站点未开放签到 - {error_msg}', account_name=account_name)
			if user_info is not None:
				user_info['checkin_inactive'] = True
			return False, user_info, None

		# 业务层限流与 ESA WAF 同属上游限流：熔断后续账号，避免延长封禁。
		if any(marker in lowered for marker in self.Config.Checkin.RATE_LIMIT_MARKERS):
			fault = self._mark_waf_blocked(f'签到接口限流：{error_msg}')
			logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
			return False, user_info, fault

		# 响应体透传了服务端数据库/网关错误，归类为上游故障
		fault = self._detect_upstream_fault(error_msg)
		if fault:
			logger.warning(f'上游服务故障 - {error_msg}', account_name=account_name)
			return False, user_info, fault

		logger.error(f'签到失败 - {error_msg}', account_name)
		return False, user_info, None

	async def _refresh_balance_after_checkin(
		self,
		result: tuple[bool, dict[str, Any] | None, UpstreamFault | None],
		account_name: str,
		refresh_user_info: Callable[[], Awaitable[dict[str, Any]]],
	) -> tuple[bool, dict[str, Any] | None, UpstreamFault | None]:
		"""真实签到成功后刷新余额；刷新失败不覆盖已确认的签到结果。"""
		success, user_info, fault = result
		if not success or fault is not None:
			return result
		if isinstance(user_info, dict) and user_info.get('checkin_already_done') is True:
			return result

		try:
			refreshed_user_info = await refresh_user_info()
		except Exception as exc:
			logger.warning(
				f'签到后余额刷新失败，沿用签到前余额快照：{type(exc).__name__}: {str(exc)[:80]}',
				tag='余额',
				account_name=account_name,
			)
			return result

		if not isinstance(refreshed_user_info, dict) or refreshed_user_info.get('success') is not True:
			if isinstance(refreshed_user_info, dict) and refreshed_user_info.get('reason') == 'waf_rate_limited':
				self._waf_blocked = True
				self._waf_cookies_cache = None
			error = refreshed_user_info.get('error') if isinstance(refreshed_user_info, dict) else '用户信息响应格式异常'
			logger.warning(
				f'签到后余额刷新失败，沿用签到前余额快照：{error or "未知错误"}',
				tag='余额',
				account_name=account_name,
			)
			return result

		refreshed = refreshed_user_info.copy()
		if isinstance(user_info, dict):
			for key, value in user_info.items():
				if key.startswith('checkin_'):
					refreshed[key] = value
		logger.info('签到后余额已刷新', tag='余额', account_name=account_name)
		return success, refreshed, fault

	@staticmethod
	def _is_valid_quota_award(value: Any) -> bool:
		"""奖励额度必须是有限的非负整数；bool 在 Python 中也是 int，需要单独排除。"""
		if isinstance(value, bool):
			return False
		if isinstance(value, int):
			return value >= 0
		if isinstance(value, float):
			return math.isfinite(value) and value >= 0 and value.is_integer()
		return False

	@classmethod
	def _validate_checkin_success(cls, result: dict[str, Any]) -> str | None:
		"""
		校验现代签到成功响应中的关键字段。

		只校验响应中实际出现的字段：站点后续增减字段时仍能正常签到，
		但 quota_awarded / checkin_date 一旦出现，就必须是可信值。
		"""
		data = result.get('data')
		if not isinstance(data, dict):
			return None

		if 'quota_awarded' in data and not cls._is_valid_quota_award(data['quota_awarded']):
			return f'quota_awarded 字段异常：{data["quota_awarded"]!r}'

		if 'checkin_date' in data:
			value = data['checkin_date']
			if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
				return f'checkin_date 格式异常：{value!r}'
			try:
				datetime.strptime(value, '%Y-%m-%d')
			except ValueError:
				return f'checkin_date 不是有效日期：{value!r}'

		return None

	@classmethod
	def _extract_awarded_quota(cls, result: dict[str, Any]) -> float | None:
		"""从签到成功响应中提取本次奖励额度。"""
		data = result.get('data')
		if not isinstance(data, dict):
			return None
		value = data.get('quota_awarded')
		if not cls._is_valid_quota_award(value):
			return None
		return float(value)

	async def _preflight_checkin_status(
		self,
		client,
		headers: dict[str, str],
		account_name: str,
	) -> CheckinStatus:
		"""
		用 GET /api/user/checkin 读取当天签到状态。

		该请求只用于减少重复 POST：状态明确已签到时直接幂等成功；明确关闭签到
		时不再提交；网络错误、非 JSON、字段缺失等无法确认的情况一律继续原
		POST 流程，避免接口演进导致漏签。
		"""
		try:
			response = await client.get(
				url=self.Config.URLs.CHECKIN,
				headers=headers,
				timeout=30,
			)
		except (httpx.TimeoutException, httpx.RequestError) as exc:
			logger.warning(
				f'签到状态预检失败，继续执行签到 - {type(exc).__name__}',
				account_name=account_name,
			)
			return self.CheckinStatus(action='proceed')

		if self._is_waf_block_response(response):
			fault = self._mark_waf_blocked(f'状态预检 HTTP {response.status_code}')
			logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
			return self.CheckinStatus(action='waf', fault=fault)

		if response.status_code >= 500:
			fault = self.UpstreamFault(
				reason='upstream_server_error',
				message=f'签到状态接口返回 HTTP {response.status_code}',
			)
			logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
			return self.CheckinStatus(action='upstream_fault', fault=fault)

		if response.status_code in (401, 403):
			return self.CheckinStatus(
				action='authentication_failed',
				message=self._build_credential_error(f'状态预检 HTTP {response.status_code}'),
			)

		if response.status_code != 200:
			logger.warning(
				f'签到状态预检返回 HTTP {response.status_code}，继续执行签到',
				account_name=account_name,
			)
			return self.CheckinStatus(action='proceed')

		try:
			result = response.json()
		except json.JSONDecodeError:
			logger.warning('签到状态预检响应不是 JSON，继续执行签到', account_name=account_name)
			return self.CheckinStatus(action='proceed')

		return self._interpret_checkin_status(result)

	def _interpret_checkin_status(self, result: Any) -> CheckinStatus:
		"""解析 GET /api/user/checkin 的响应；无法确认时返回 proceed。"""
		if not isinstance(result, dict) or result.get('success') is not True:
			return self.CheckinStatus(action='proceed')

		data = result.get('data')
		if not isinstance(data, dict):
			return self.CheckinStatus(action='proceed')

		if data.get('enabled') is False:
			return self.CheckinStatus(action='inactive', message='站点当前未开放签到')
		if data.get('enabled') is not True:
			return self.CheckinStatus(action='proceed')

		stats = data.get('stats')
		checked_in_today = stats.get('checked_in_today') if isinstance(stats, dict) else None
		if checked_in_today is True:
			return self.CheckinStatus(action='already_done', message='今日已签到')
		if checked_in_today is False:
			return self.CheckinStatus(action='proceed')

		# 字段缺失或类型异常时不擅自跳过签到
		return self.CheckinStatus(action='proceed')

	async def _try_browser_fallback(
		self,
		account_info: dict[str, Any],
		account_name: str,
		privacy_handler: PrivacyHandler,
		fallback_user_info: dict[str, Any] | None,
		fallback_fault: UpstreamFault | None,
	) -> tuple[bool, dict[str, Any] | None, UpstreamFault | None]:
		"""接口签到失败后，尝试用完整浏览器会话重新登录并签到。"""
		if not self._can_use_browser_fallback(account_info):
			return False, fallback_user_info, fallback_fault

		reason = (fallback_user_info or {}).get('reason')
		eligible_reasons = (
			'waf_rate_limited',
			'authentication_failed',
			'credential_refresh_failed',
			'timeout',
			'network_error',
		)
		if fallback_fault is None and reason not in eligible_reasons:
			return False, fallback_user_info, fallback_fault

		logger.warning('接口签到未完成，改用浏览器完整流程重试', account_name=account_name)
		# 接口路径命中 WAF 时会先熔断；浏览器兜底需要重新获得一次尝试机会。
		was_waf_blocked = self._waf_blocked
		self._waf_blocked = False
		result = await self._check_in_with_browser(account_info, account_name, privacy_handler)
		if result[0]:
			# 浏览器路径可用时，后续账号直接走浏览器，避免再次触发接口 WAF。
			self._browser_mode = True
			self._waf_blocked = False
			self._waf_cookies_cache = None
		elif was_waf_blocked and not self._waf_blocked:
			# 浏览器兜底也没有证明接口已恢复时，保持熔断，避免后续账号继续撞 WAF。
			self._waf_blocked = True
		return result

	def _can_use_browser_fallback(self, account_info: dict[str, Any]) -> bool:
		"""浏览器兜底需要账号密码；只有登录会话时无法复用浏览器登录页。"""
		if not self._browser_checkin_enabled():
			return False
		return bool(account_info.get('username') and account_info.get('password'))

	def _browser_checkin_enabled(self) -> bool:
		"""是否允许在接口失败后切换到完整浏览器流程。"""
		value = os.getenv(self.Config.Env.BROWSER_CHECKIN_ENABLED, 'false').strip().lower()
		return value not in ('0', 'false', 'no', 'off')

	async def _check_in_with_browser(
		self,
		account_info: dict[str, Any],
		account_name: str,
		privacy_handler: PrivacyHandler,
	) -> tuple[bool, dict[str, Any] | None, UpstreamFault | None]:
		"""用 Playwright 打开真实登录页，在页面上下文完成登录、查询余额和签到。"""
		username = account_info.get('username')
		password = account_info.get('password')
		if not username or not password:
			return (
				False,
				{'success': False, 'error': '未配置 username/password，无法使用浏览器兜底', 'reason': 'browser_error'},
				None,
			)

		browser = None
		context = None
		try:
			async with async_playwright() as p:
				browser = await self._launch_browser(p, account_name)
				context = await browser.new_context(
					user_agent=' '.join(self.Config.Browser.USER_AGENT_PARTS),
					viewport={'width': 1920, 'height': 1080},
				)
				page = await context.new_page()

				logger.processing('浏览器兜底：打开登录页并等待 WAF 校验...', account_name)
				await page.goto(self.Config.URLs.SIGN_IN, wait_until='domcontentloaded', timeout=60000)
				form_ready = True
				try:
					await page.wait_for_selector('input[name="username"]', state='visible', timeout=20000)
				except Exception:
					form_ready = False
					logger.warning('浏览器兜底：未检测到登录表单，继续使用页面上下文请求接口', account_name=account_name)

				waf_cookies = await self._wait_for_waf_cookies(context)
				if not waf_cookies:
					error = '浏览器兜底：登录页未获得完整 WAF cookies'
					logger.error(error, account_name=account_name)
					return False, {'success': False, 'error': error, 'reason': 'browser_error'}, None
				logger.info(f'浏览器兜底：页面已就绪（登录表单：{"是" if form_ready else "否"}）', account_name)

				login_payload = await self._browser_fetch(
					page,
					'/api/user/login?turnstile=',
					{
						'method': 'POST',
						'headers': {
							'Content-Type': 'application/json',
							'X-Requested-With': 'XMLHttpRequest',
						},
						'body': json.dumps({'username': username, 'password': password}),
					},
				)
				login_status = login_payload.get('status')
				login_text = str(login_payload.get('text') or '')
				if self._is_waf_text(login_text) or login_status == 429:
					fault = self._mark_waf_blocked(f'HTTP {login_status}')
					logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
					return False, None, fault
				if login_status == 409:
					try:
						_err = json.loads(login_text)
					except json.JSONDecodeError:
						_err = {}
					code = str(_err.get('code') or '') if isinstance(_err, dict) else ''
					message = str(_err.get('message') or '') if isinstance(_err, dict) else ''
					if self._is_session_limit(login_status, code, message):
						return False, {'success': False, 'error': f'{self.SESSION_LIMIT_MARKER}：浏览器登录被拒 HTTP 409 {code} {message}'.strip(), 'reason': 'session_limit'}, None
				if login_status != 200:
					if isinstance(login_status, int) and login_status >= 500:
						fault = self.UpstreamFault(
							reason='upstream_server_error',
							message=f'浏览器登录返回 HTTP {login_status}',
						)
						logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
						return False, None, fault
					return (
						False,
						{
							'success': False,
							'error': self._build_credential_error(f'浏览器登录返回 HTTP {login_status}'),
							'reason': 'credential_refresh_failed',
						},
						None,
					)

				try:
					login_result = json.loads(login_text)
				except json.JSONDecodeError:
					if self._looks_like_html_text(login_text):
						fault = self._mark_waf_blocked(f'HTTP {login_status} 非 JSON 页面')
						logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
						return False, None, fault
					return False, {
						'success': False,
						'error': '浏览器登录未返回有效 JSON',
						'reason': 'browser_error',
					}, None

				if not login_result.get('success'):
					message = str(login_result.get('message') or '账号或密码错误')
					lowered_message = message.lower()
					if 'turnstile' in lowered_message or 'captcha' in lowered_message or '验证码' in message:
						return False, {
							'success': False,
							'error': f'浏览器登录需要交互式验证：{message}',
							'reason': 'browser_error',
						}, None
					return False, {
						'success': False,
						'error': f'自动刷新账号凭据失败：{message}',
						'reason': 'credential_refresh_failed',
					}, None

				bundle = self._parse_auth_bundle(login_result)
				if not bundle:
					return False, {
						'success': False,
						'error': '浏览器登录响应缺少访问令牌或用户 ID',
						'reason': 'browser_error',
					}, None

				bundle['cookies'] = {}
				for _name in self.SESSION_COOKIE_NAMES:
					_val = await self._get_browser_cookie(context, _name)
					if _val:
						bundle['cookies'][_name] = _val
				if not bundle['cookies'].get(self.REFRESH_COOKIE):
					logger.warning('浏览器登录未签发 new_api_refresh cookie，下次运行将回退到账号密码登录', tag='凭据')
				try:
					_revoke_headers = {'Authorization': f"Bearer {bundle['access_token']}", 'X-Requested-With': 'XMLHttpRequest'}
					if bundle.get('session_id'):
						_revoke_headers['X-Auth-Session'] = str(bundle['session_id'])
					await self._browser_fetch(page, '/api/user/sessions/revoke-others', {'method': 'POST', 'headers': _revoke_headers})
				except Exception:
					logger.warning('浏览器撤销其他登录会话失败，不阻断签到', tag='凭据')
				self._apply_auth_bundle(account_info, bundle)
				self.refreshed_credentials_count += 1
				self._mark_account_updated(account_info)
				access_token = bundle['access_token']
				logger.success('浏览器兜底：登录成功', account_name)

				# 从个人页发起请求，保证 Referer/Origin 与站点自身签到请求一致。
				await page.goto(self.Config.URLs.PROFILE, wait_until='domcontentloaded', timeout=60000)
				await page.wait_for_timeout(1500)

				user_payload = await self._browser_fetch(
					page,
					'/api/user/self',
					{'headers': {'Authorization': f'Bearer {access_token}'}},
				)
				user_info = self._parse_browser_user_info(user_payload, privacy_handler)
				if user_info.get('reason') == 'waf_rate_limited':
					fault = self._build_waf_fault(f'HTTP {user_payload.get("status")}')
					self._waf_blocked = True
					self._waf_cookies_cache = None
					logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
					return False, user_info, fault
				if not user_info.get('success'):
					user_status = user_payload.get('status')
					if isinstance(user_status, int) and user_status >= 500:
						fault = self.UpstreamFault(
							reason='upstream_server_error',
							message=f'浏览器获取用户信息返回 HTTP {user_status}',
						)
						logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
						return False, user_info, fault
					logger.warning(user_info.get('error', '未知错误'), account_name)
					return False, user_info, None

				resolved_name = user_info.get('account_name')
				if resolved_name and account_info.get('name') != resolved_name:
					account_info['name'] = resolved_name
					self._mark_account_updated(account_info)
				logger.info(user_info['display'], account_name)

				# 与接口流程一致：先读取当天签到状态，已签到时不再重复 POST。
				# 状态预检是可选的优化请求，超时或失败时必须继续签到，
				# 不能因为一次预检失败就熔断本次运行的后续账号。
				try:
					status_payload = await self._browser_fetch(
						page,
						self.Config.URLs.CHECKIN,
						{'headers': {'Authorization': f'Bearer {access_token}', 'X-Requested-With': 'XMLHttpRequest'}},
					)
				except Exception as exc:
					logger.warning(
						f'浏览器兜底：签到状态预检失败，继续执行签到 - {type(exc).__name__}',
						account_name=account_name,
					)
					status_payload = None

				if status_payload is not None:
					status_code = status_payload.get('status')
					status_text = str(status_payload.get('text') or '')
					if self._is_waf_text(status_text) or status_code == 429:
						fault = self._mark_waf_blocked(f'HTTP {status_code}')
						logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
						return False, user_info, fault
					if isinstance(status_code, int) and status_code >= 500:
						fault = self.UpstreamFault(
							reason='upstream_server_error',
							message=f'浏览器签到状态接口返回 HTTP {status_code}',
						)
						logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
						return False, user_info, fault
					if status_code in (401, 403):
						return False, {
							'success': False,
							'error': self._build_credential_error(f'浏览器签到状态预检返回 HTTP {status_code}'),
							'reason': 'authentication_failed',
						}, None
					if status_code == 200:
						try:
							status_result = json.loads(status_text)
						except json.JSONDecodeError:
							status_result = None
						if isinstance(status_result, dict):
							interpreted = self._interpret_checkin_status(status_result)
							if interpreted.action == 'already_done':
								logger.info('浏览器兜底：今日已签到，跳过重复签到请求', account_name=account_name)
								if user_info is not None:
									user_info['checkin_already_done'] = True
								return True, user_info, None
							if interpreted.action == 'inactive':
								logger.warning(
									interpreted.message or '站点当前未开放签到',
									account_name=account_name,
								)
								if user_info is not None:
									user_info['checkin_inactive'] = True
								return False, user_info, None

				checkin_payload = await self._browser_fetch(
					page,
					self.Config.URLs.CHECKIN,
					{
						'method': 'POST',
						'headers': {
							'Authorization': f'Bearer {access_token}',
							'X-Requested-With': 'XMLHttpRequest',
						},
					},
				)
				checkin_status = checkin_payload.get('status')
				checkin_text = str(checkin_payload.get('text') or '')
				if self._is_waf_text(checkin_text) or checkin_status == 429:
					fault = self._mark_waf_blocked(f'HTTP {checkin_status}')
					logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
					return False, user_info, fault
				if checkin_status != 200:
					if isinstance(checkin_status, int) and checkin_status >= 500:
						fault = self.UpstreamFault(
							reason='upstream_server_error',
							message=f'浏览器签到返回 HTTP {checkin_status}',
						)
						logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
						return False, user_info, fault
					return False, {
						'success': False,
						'error': f'浏览器签到返回 HTTP {checkin_status}',
						'reason': 'browser_error',
					}, None

				try:
					checkin_result = json.loads(checkin_text)
				except json.JSONDecodeError:
					if self._looks_like_html_text(checkin_text):
						fault = self._mark_waf_blocked(f'HTTP {checkin_status} 非 JSON 页面')
						logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
						return False, user_info, fault
					return False, {
						'success': False,
						'error': '浏览器签到未返回有效 JSON',
						'reason': 'browser_error',
					}, None

				async def refresh_browser_user_info() -> dict[str, Any]:
					refreshed_payload = await self._browser_fetch(
						page,
						'/api/user/self',
						{'headers': {'Authorization': f'Bearer {access_token}'}},
					)
					return self._parse_browser_user_info(refreshed_payload, privacy_handler)

				return await self._refresh_balance_after_checkin(
					self._handle_checkin_result(checkin_result, user_info, account_name),
					account_name,
					refresh_browser_user_info,
				)

		except Exception as exc:
			return self._classify_browser_exception(exc, account_name)
		finally:
			if context:
				try:
					await context.close()
				except Exception:
					pass
			if browser:
				try:
					await browser.close()
				except Exception:
					pass

	async def _browser_fetch(self, page, url: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
		"""在页面上下文执行同源 fetch，复用浏览器的 TLS/HTTP2 指纹和 cookies。"""
		return await page.evaluate(
			"""
			async ({ url, options, timeoutMs }) => {
				const response = await fetch(url, { ...(options ?? {}), signal: AbortSignal.timeout(timeoutMs) });
				const text = await response.text();
				return { status: response.status, text };
			}
			""",
			{
				'url': url,
				'options': options or {},
				'timeoutMs': self.Config.Browser.FETCH_TIMEOUT_MS,
			},
		)

	@staticmethod
	async def _get_browser_cookie(context, name: str) -> str:
		"""从 Playwright 浏览器上下文读取指定 cookie 值。"""
		try:
			cookies = await context.cookies()
		except Exception:
			return ''
		for cookie in cookies:
			if cookie.get('name') == name:
				value = cookie.get('value')
				if isinstance(value, str):
					return value
		return ''

	async def _wait_for_waf_cookies(self, context, timeout_ms: int | None = None) -> dict[str, str]:
		"""等待 ESA 挑战脚本写入完整的 WAF cookies。"""
		if timeout_ms is None:
			timeout_ms = self.Config.Browser.WAF_COOKIE_WAIT_MS

		deadline = time.monotonic() + timeout_ms / 1000
		while True:
			try:
				cookies = await context.cookies()
			except Exception:
				cookies = []

			values = {
				cookie.get('name'): cookie.get('value')
				for cookie in cookies
				if isinstance(cookie, dict) and isinstance(cookie.get('value'), str)
			}
			if all(values.get(name) for name in self.Config.WAF.COOKIE_NAMES):
				return {name: values[name] for name in self.Config.WAF.COOKIE_NAMES}
			if time.monotonic() >= deadline:
				return {}
			await asyncio.sleep(0.5)

	def _parse_browser_user_info(
		self,
		payload: dict[str, Any],
		privacy_handler: PrivacyHandler,
	) -> dict[str, Any]:
		"""解析浏览器上下文请求 `/api/user/self` 的结果。"""
		status = payload.get('status')
		text = str(payload.get('text') or '')
		if self._is_waf_text(text) or status == 429:
			return {
				'success': False,
				'error': self._build_waf_fault(f'HTTP {status}').message,
				'reason': 'waf_rate_limited',
			}
		if status in (401, 403):
			return {
				'success': False,
				'error': self._build_credential_error(f'HTTP {status}'),
				'reason': 'authentication_failed',
			}
		if status != 200:
			return {
				'success': False,
				'error': f'获取用户信息失败：HTTP {status}',
				'reason': 'http_error',
			}

		try:
			data = json.loads(text)
		except json.JSONDecodeError:
			if self._looks_like_html_text(text):
				return {
					'success': False,
					'error': self._build_waf_fault(f'HTTP {status} 非 JSON 页面').message,
					'reason': 'waf_rate_limited',
				}
			return {
				'success': False,
				'error': '用户信息接口返回无效 JSON',
				'reason': 'browser_error',
			}
		return self._format_user_info_data(data, privacy_handler)

	def _format_user_info_data(
		self,
		data: Any,
		privacy_handler: PrivacyHandler,
	) -> dict[str, Any]:
		"""把 `/api/user/self` 的 JSON 统一转换为应用层使用的用户信息。"""
		if not isinstance(data, dict):
			return {
				'success': False,
				'error': '获取用户信息失败：API 错误',
				'reason': 'api_error',
			}

		if not data.get('success'):
			message = str(data.get('message', '获取用户信息失败：API 错误'))
			reason = self._classify_user_info_failure(message)
			return {
				'success': False,
				'error': self._build_credential_error(message) if reason == 'authentication_failed' else message,
				'reason': reason,
			}

		user_data = data.get('data')
		if not isinstance(user_data, dict):
			user_data = {}
		quota = round(user_data.get('quota', 0) / 500000, 2)
		used_quota = round(user_data.get('used_quota', 0) / 500000, 2)
		account_name = self._extract_account_name(user_data)
		return {
			'success': True,
			'quota': quota,
			'used_quota': used_quota,
			'account_name': account_name,
			'display': privacy_handler.get_safe_balance_display(quota=quota, used=used_quota),
		}

	def _is_waf_text(self, text: str) -> bool:
		"""判断响应文本是否命中阿里云 ESA WAF 限流或挑战页特征。"""
		lowered = (text or '').lower()
		markers = (*self.Config.WAF.BLOCK_MARKERS, *self.Config.WAF.CHALLENGE_MARKERS)
		return any(marker in lowered for marker in markers)

	@staticmethod
	def _looks_like_html_text(text: str) -> bool:
		"""判断响应文本是否是 HTML 页面（WAF 挑战页或登录重定向页）。"""
		lowered = (text or '').lstrip().lower()
		return lowered.startswith('<!doctype html') or lowered.startswith('<html') or '<html' in lowered[:500]

	def _classify_browser_exception(
		self,
		exc: Exception,
		account_name: str,
	) -> tuple[bool, dict[str, Any] | None, UpstreamFault | None]:
		"""把浏览器兜底异常区分为上游故障或本地浏览器问题。"""
		detail = str(exc).strip()
		lowered = detail.lower()
		if any(marker in lowered for marker in self.Config.WAF.BROWSER_UPSTREAM_MARKERS):
			self._waf_blocked = True
			self._waf_cookies_cache = None
			fault = self.UpstreamFault(
				reason='browser_upstream_fault',
				message=f'浏览器兜底加载 AnyRouter 失败（{detail[:80]}），已暂停本次运行的后续请求',
			)
			logger.warning(f'上游服务故障 - {fault.message}', account_name=account_name)
			return False, None, fault

		error = f'浏览器兜底失败（{detail[:80] or "未知错误"}）'
		logger.error(error, account_name=account_name)
		return False, {'success': False, 'error': error, 'reason': 'browser_error'}, None

	async def _launch_browser(self, playwright, account_name: str):
		"""优先启动完整 Chromium；缓存缺少完整浏览器时回退到默认发行版。"""
		headless = self._is_ci_environment()
		try:
			return await playwright.chromium.launch(
				headless=headless,
				channel='chromium',
				args=self.Config.Browser.ARGS,
			)
		except Exception as exc:
			# Playwright 默认的无头 shell 在部分网络环境下 TLS 握手失败，
			# 因此优先使用完整 Chromium；仅当完整浏览器不可用时才回退。
			logger.warning(
				f'完整 Chromium 启动失败，回退到默认浏览器（{str(exc)[:80]}）',
				account_name=account_name,
			)
			return await playwright.chromium.launch(
				headless=headless,
				args=self.Config.Browser.ARGS,
			)

	@staticmethod
	def _is_ci_environment() -> bool:
		"""CI 环境使用 headless 浏览器；本地保留可见窗口便于排查。"""
		return any(
			os.getenv(env) == 'true'
			for env in (CheckinService.Config.Env.CI, CheckinService.Config.Env.GITHUB_ACTIONS)
		)

	def _build_api_headers(self, access_token: str = '') -> dict[str, str]:
		"""构造 AnyRouter 同源 API 请求头，使用新版 Bearer 鉴权。"""
		headers = {
			'User-Agent': ' '.join(self.Config.Browser.USER_AGENT_PARTS),
			'Referer': self.Config.URLs.CONSOLE,
			'Origin': self.Config.URLs.BASE,
			'Accept': 'application/json, text/plain, */*',
			'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
			'Accept-Encoding': 'gzip, deflate, br, zstd',
			'Connection': 'keep-alive',
			'Sec-Fetch-Dest': 'empty',
			'Sec-Fetch-Mode': 'cors',
			'Sec-Fetch-Site': 'same-origin',
		}
		if access_token:
			headers['Authorization'] = f'Bearer {access_token}'
		return headers

	def _get_valid_access_token(self, account_info: dict[str, Any]) -> str:
		"""返回尚未过期的访问令牌；缺少到期时间时先按可用处理，401 后再刷新。"""
		token = account_info.get('access_token')
		if not isinstance(token, str) or not token.strip():
			return ''

		expires_at = self._parse_timestamp(account_info.get('access_expires_at'))
		if expires_at is not None and expires_at <= time.time() + 60:
			return ''

		return token.strip()

	@staticmethod
	def _parse_timestamp(value: Any) -> float | None:
		"""兼容 epoch 秒与 ISO 8601 两种到期时间格式。"""
		if isinstance(value, bool):
			return None
		if isinstance(value, (int, float)):
			return float(value)
		if not isinstance(value, str) or not value.strip():
			return None

		text = value.strip()
		try:
			return float(text)
		except ValueError:
			pass

		try:
			return datetime.fromisoformat(text.replace('Z', '+00:00')).timestamp()
		except ValueError:
			return None

	@staticmethod
	def _read_response_text(response: Any) -> str:
		"""安全读取响应文本，兼容测试中的 Mock 响应。"""
		text = getattr(response, 'text', '')
		return text if isinstance(text, str) else ''

	def _is_waf_block_response(self, response: Any) -> bool:
		"""识别阿里云 ESA 的限流页面；这类 403/200 HTML 不是账号凭据失效。"""
		status = getattr(response, 'status_code', None)
		if status == 429:
			return True

		return self._is_waf_text(self._read_response_text(response))

	@classmethod
	def _looks_like_html_response(cls, response: Any) -> bool:
		"""识别非 JSON 的 HTML 页面；登录页/挑战页通常意味着请求未到达业务接口。"""
		text = cls._read_response_text(response).lstrip().lower()
		return text.startswith('<!doctype html') or text.startswith('<html') or '<html' in text[:500]

	def _mark_waf_blocked(self, detail: str = 'HTTP 403') -> UpstreamFault:
		"""记录 WAF 限流并生成上游故障，后续账号不再发起请求。"""
		self._waf_blocked = True
		self._waf_cookies_cache = None
		return self._build_waf_fault(detail)

	def _build_waf_fault(self, detail: str = 'HTTP 403') -> UpstreamFault:
		"""构造 WAF 限流的上游故障描述。"""
		return self.UpstreamFault(
			reason='waf_rate_limited',
			message=f'AnyRouter WAF 频率限制（{detail}）：已暂停本次运行的后续请求，避免延长封禁',
		)

	@staticmethod
	def _get_cookie_value(client: Any, name: str) -> str:
		"""从 httpx CookieJar 中读取指定 cookie，忽略 Mock 与非字符串值。"""
		cookies = getattr(client, 'cookies', None)
		if cookies is None:
			return ''

		try:
			value = cookies.get(name)
		except Exception:
			value = None
		if isinstance(value, str) and value:
			return value

		jar = getattr(cookies, 'jar', None)
		if jar is None:
			return ''
		try:
			for cookie in jar:
				if getattr(cookie, 'name', None) == name:
					cookie_value = getattr(cookie, 'value', '')
					if isinstance(cookie_value, str):
						return cookie_value
		except TypeError:
			pass
		return ''


	@classmethod
	def _error_detail(cls, response: Any) -> tuple[str, str]:
		"""脱敏提取响应 code/message（截断、去换行），供 409 等分类。"""
		code = message = ''
		try:
			result = response.json()
		except Exception:
			result = None
		if isinstance(result, dict):
			code = str(result.get('code') or '')
			message = str(result.get('message') or '')
		clean = lambda v: re.sub(r'\s+', ' ', v).strip()[:160]
		return clean(code), clean(message)

	@classmethod
	def _is_session_limit(cls, status: Any, code: str, message: str) -> bool:
		text = f'{code} {message}'.upper()
		return status == 409 and any(k in text for k in ('SESSION_LIMIT', 'ISSUANCE_LIMIT', '会话数量', '会话上限', '活跃登录会话')) or 'AUTH_SESSION_LIMIT' in text or 'AUTH_SESSION_ISSUANCE_LIMIT' in text

	def _collect_session_cookies(self, client: Any) -> dict[str, str]:
		return {n: v for n in self.SESSION_COOKIE_NAMES if (v := self._get_cookie_value(client, n))}

	async def _revoke_other_sessions(self, client: Any, bundle: dict[str, Any]) -> None:
		"""密码新建会话后撤销历史累积会话；失败只告警不阻断签到。"""
		headers = self._build_api_headers(bundle.get('access_token'))
		if bundle.get('session_id'):
			headers['X-Auth-Session'] = str(bundle['session_id'])
		try:
			response = await client.post(url=self.Config.URLs.SESSIONS_REVOKE_OTHERS, headers=headers, timeout=30)
		except Exception as exc:
			logger.warning(f'撤销其他登录会话失败（{type(exc).__name__}），不阻断签到', tag='凭据')
			return
		if getattr(response, 'status_code', None) == 200:
			logger.info('已撤销其他登录会话，保留当前会话', tag='凭据')
		else:
			code, message = self._error_detail(response)
			logger.warning(f'撤销其他登录会话返回 HTTP {response.status_code} {code} {message}，不阻断签到', tag='凭据')

	async def _refresh_account_credentials(
		self,
		client: httpx.AsyncClient,
		account_info: dict[str, Any],
	) -> tuple[str | None, UpstreamFault | None]:
		"""刷新访问令牌（优先静默刷新，失败后回退账号密码登录）；成功时原地更新账号。"""
		bundle, refresh_error, refresh_fault = await self._refresh_access_token(client, account_info)
		if refresh_fault:
			return None, refresh_fault
		if bundle:
			self._apply_auth_bundle(account_info, bundle)
			self.refreshed_credentials_count += 1
			self._mark_account_updated(account_info)
			logger.success('账号访问令牌已自动刷新')
			return None, None

		username = account_info.get('username')
		password = account_info.get('password')
		if not username or not password:
			detail = f'（{refresh_error}）' if refresh_error else ''
			return f'未配置 username/password，无法自动刷新账号凭据{detail}', None

		if refresh_error:
			logger.info(f'静默刷新不可用（{refresh_error}），改用账号密码登录', tag='凭据')

		login_headers = self._build_api_headers()
		login_headers.update({
			'Referer': self.Config.URLs.LOGIN,
			'Content-Type': 'application/json',
		})  # fmt: skip

		try:
			response = await client.post(
				url=self.Config.URLs.AUTH_LOGIN,
				params={'turnstile': ''},
				headers=login_headers,
				json={'username': username, 'password': password},
				timeout=30,
			)
		except httpx.TimeoutException as exc:
			return f'自动刷新账号凭据失败：登录请求超时（{type(exc).__name__}）', None
		except httpx.RequestError as exc:
			return f'自动刷新账号凭据失败：登录网络错误（{type(exc).__name__}）', None

		if self._is_waf_block_response(response):
			return None, self._mark_waf_blocked(f'HTTP {response.status_code}')

		if response.status_code != 200:
			code, message = self._error_detail(response)
			detail = ' '.join(x for x in (code, message) if x)
			if self._is_session_limit(response.status_code, code, message):
				return f'{self.SESSION_LIMIT_MARKER}：登录被拒 HTTP 409 {detail}；需撤销其他会话或重置密码，不再重试登录', None
			return f'自动刷新账号凭据失败：登录接口返回 HTTP {response.status_code} {detail}'.strip(), None

		try:
			result = response.json()
		except json.JSONDecodeError:
			if self._looks_like_html_response(response):
				return None, self._mark_waf_blocked(f'HTTP {response.status_code} 非 JSON 页面')
			return '自动刷新账号凭据失败：登录接口未返回有效 JSON', None

		if not result.get('success'):
			message = str(result.get('message', '账号或密码错误'))
			return f'自动刷新账号凭据失败：{message}', None

		bundle = self._parse_auth_bundle(result)
		if not bundle:
			return '自动刷新账号凭据失败：登录响应缺少访问令牌或用户 ID', None

		bundle['cookies'] = self._collect_session_cookies(client)
		if not bundle['cookies'].get(self.REFRESH_COOKIE):
			logger.warning('登录响应未签发 new_api_refresh cookie，下次运行将回退到账号密码登录', tag='凭据')
		await self._revoke_other_sessions(client, bundle)
		self._apply_auth_bundle(account_info, bundle)
		self.refreshed_credentials_count += 1
		self._mark_account_updated(account_info)
		logger.success('账号凭据已自动刷新')
		return None, None

	async def _refresh_access_token(
		self,
		client: httpx.AsyncClient,
		account_info: dict[str, Any] | None = None,
	) -> tuple[dict[str, Any] | None, str | None, UpstreamFault | None]:
		"""使用 HttpOnly new_api_refresh 静默换取新的访问令牌。"""
		if not self._get_cookie_value(client, self.REFRESH_COOKIE):
			return None, None, None

		headers = self._build_api_headers()
		sid = (account_info or {}).get('auth_session_id')
		if sid:
			headers['X-Auth-Session'] = str(sid)
		headers.update({
			'Referer': self.Config.URLs.PROFILE,
			'X-Requested-With': 'XMLHttpRequest',
		})  # fmt: skip

		try:
			response = await client.post(
				url=self.Config.URLs.AUTH_REFRESH,
				headers=headers,
				timeout=30,
			)
		except httpx.TimeoutException as exc:
			return None, f'静默刷新超时（{type(exc).__name__}）', None
		except httpx.RequestError as exc:
			return None, f'静默刷新网络错误（{type(exc).__name__}）', None

		if self._is_waf_block_response(response):
			return None, None, self._mark_waf_blocked(f'HTTP {response.status_code}')

		if response.status_code in (401, 403):
			return None, '登录会话已失效', None
		if response.status_code != 200:
			code, message = self._error_detail(response)
			return None, f'静默刷新返回 HTTP {response.status_code} {code} {message}'.strip(), None

		try:
			result = response.json()
		except json.JSONDecodeError:
			if self._looks_like_html_response(response):
				return None, None, self._mark_waf_blocked(f'HTTP {response.status_code} 非 JSON 页面')
			return None, '静默刷新未返回有效 JSON', None

		if not result.get('success'):
			message = str(result.get('message', '访问令牌刷新失败'))
			return None, message, None

		bundle = self._parse_auth_bundle(result)
		if not bundle:
			return None, '静默刷新响应缺少访问令牌或用户 ID', None

		bundle['cookies'] = self._collect_session_cookies(client)
		return bundle, None, None

	def _parse_auth_bundle(self, result: Any) -> dict[str, Any] | None:
		"""解析登录/刷新接口返回的 auth bundle（访问令牌 + 用户）。"""
		if not isinstance(result, dict) or not result.get('success'):
			return None

		data = result.get('data')
		if not isinstance(data, dict):
			return None

		token = data.get('access_token')
		if not isinstance(token, str) or not token.strip():
			return None

		user = data.get('user') if isinstance(data.get('user'), dict) else {}
		api_user = user.get('id')
		if api_user is None:
			api_user = data.get('id')
		api_user = str(api_user).strip() if api_user is not None else ''
		if not api_user:
			return None

		session = data.get('session') if isinstance(data.get('session'), dict) else {}
		sid = data.get('session_id') or data.get('sid') or session.get('id') or session.get('sid')
		return {
			'session_id': str(sid).strip() if sid else None,
			'access_token': token.strip(),
			'access_expires_at': data.get('access_expires_at'),
			'api_user': api_user,
			'account_name': self._extract_account_name(user) or self._extract_account_name(data),
		}

	@staticmethod
	def _apply_auth_bundle(account_info: dict[str, Any], bundle: dict[str, Any]) -> None:
		"""把 auth bundle 写回账号配置，供下一次运行直接使用或静默刷新。"""
		account_info['access_token'] = bundle['access_token']

		expires_at = bundle.get('access_expires_at')
		if expires_at is None:
			account_info.pop('access_expires_at', None)
		else:
			account_info['access_expires_at'] = expires_at

		account_info['api_user'] = bundle['api_user']

		cookies = bundle.get('cookies') or {}
		if bundle.get('session_cookie') and not cookies:
			cookies = {'new_api_has_session': bundle['session_cookie']}
		account_info['cookies'] = dict(cookies)
		if bundle.get('session_id'):
			account_info['auth_session_id'] = bundle['session_id']

	def _purge_stale_cookies(self, client: Any) -> None:
		"""只保留 WAF cookies 与新版登录会话，移除已失效的旧版 cookie。"""
		cookies = getattr(client, 'cookies', None)
		if cookies is None:
			return

		keep = set(self.Config.WAF.COOKIE_NAMES) | set(self.SESSION_COOKIE_NAMES)
		try:
			cookie_names = list(cookies.keys())
		except TypeError:
			return

		for name in cookie_names:
			if name not in keep:
				cookies.delete(name)

	async def _post_checkin_with_retry(
		self,
		client,
		headers: dict[str, str],
		account_name: str,
	):
		"""
		执行签到请求，对超时这类瞬时网络故障做有限重试

		基础设施预检只覆盖签到开始前的可达性，单个账号的签到请求仍可能撞上
		网络抖动。这里只重试超时，凭据错误、业务错误一律交由调用方按原逻辑处理。

		Args:
		    client: httpx 客户端
		    headers: 签到请求头
		    account_name: 账号名称（用于日志）

		Returns:
		    httpx 响应对象

		Raises:
		    httpx.TimeoutException: 所有尝试都超时时抛出最后一次异常
		"""
		max_attempts = self.Config.Retry.CHECKIN_MAX_ATTEMPTS
		delay_seconds = self.Config.Retry.DELAY_SECONDS
		last_error: httpx.TimeoutException | None = None

		for attempt in range(1, max_attempts + 1):
			try:
				return await client.post(
					url=self.Config.URLs.CHECKIN,
					headers=headers,
					timeout=30,
				)
			except httpx.TimeoutException as exc:
				last_error = exc
				if attempt < max_attempts:
					logger.warning(
						message=f'签到请求超时，{delay_seconds} 秒后重试 {attempt + 1}/{max_attempts}',
						account_name=account_name,
					)
					await asyncio.sleep(delay_seconds)

		assert last_error is not None
		raise last_error

	async def _get_waf_cookies_with_playwright(self, account_name: str) -> dict[str, str] | None:
		"""
		获取 WAF cookies，浏览器超时等瞬时故障会有限重试

		Args:
		    account_name: 账号名称（用于日志）

		Returns:
		    dict[str, str] | None: WAF cookies 字典，重试耗尽仍失败返回 None
		"""
		max_attempts = self.Config.Retry.WAF_MAX_ATTEMPTS
		delay_seconds = self.Config.Retry.DELAY_SECONDS
		self._last_waf_error = None

		# WAF cookies 在一个运行周期内可复用，避免为每个账号重复启动浏览器并刺激频率控制
		if self._waf_cookies_cache:
			return self._waf_cookies_cache

		for attempt in range(1, max_attempts + 1):
			waf_cookies = await self._fetch_waf_cookies_once(account_name)
			if waf_cookies:
				self._waf_cookies_cache = waf_cookies
				return waf_cookies

			if attempt < max_attempts:
				logger.warning(
					message=f'获取 WAF cookies 失败，{delay_seconds} 秒后重试 {attempt + 1}/{max_attempts}',
					account_name=account_name,
				)
				await asyncio.sleep(delay_seconds)

		return None

	async def _fetch_waf_cookies_once(self, account_name: str) -> dict[str, str] | None:
		"""
		使用 Playwright 获取 WAF cookies（无痕模式），单次尝试

		Args:
		    account_name: 账号名称（用于日志）

		Returns:
		    dict[str, str] | None: WAF cookies 字典，失败返回 None
		"""
		logger.processing('正在启动浏览器获取 WAF cookies...', account_name)

		browser = None
		context = None

		try:
			async with async_playwright() as p:
				# 使用标准无痕模式，避免临时目录的潜在问题
				# CI 环境使用 headless 模式，本地开发可以看到浏览器界面
				browser = await self._launch_browser(p, account_name)

				context = await browser.new_context(
					user_agent=' '.join(self.Config.Browser.USER_AGENT_PARTS),
					viewport={'width': 1920, 'height': 1080},
				)

				page = await context.new_page()

				logger.processing('步骤 1: 访问登录页面获取初始 cookies...', account_name)

				# networkidle 在 SPA + WAF 挑战页上容易一直无法稳定；
				# 先等待 DOM 就绪，再轮询挑战脚本写入的 WAF cookies。
				await page.goto(self.Config.URLs.LOGIN, wait_until='domcontentloaded', timeout=60000)
				waf_cookies = await self._wait_for_waf_cookies(context)

				logger.info(f'步骤 1 后获得 {len(waf_cookies)} 个 WAF cookies', account_name)

				missing_cookies = [c for c in self.Config.WAF.COOKIE_NAMES if c not in waf_cookies]

				if missing_cookies:
					self._last_waf_error = f'缺少 WAF cookies: {missing_cookies}'
					logger.error(f'缺少 WAF cookies: {missing_cookies}', account_name)
					return None

				logger.success('成功获取所有 WAF cookies', account_name)

				return waf_cookies

		except Exception as e:
			self._last_waf_error = str(e)
			logger.error(
				message=f'获取 WAF cookies 时发生错误：{e}',
				account_name=account_name,
				exc_info=True,
			)
			return None

		finally:
			# 确保资源被正确释放
			if context:
				try:
					await context.close()
				except Exception:
					pass
			if browser:
				try:
					await browser.close()
				except Exception:
					pass

	async def _get_user_info(
		self,
		client,
		headers: dict[str, str],
		privacy_handler: PrivacyHandler,
	) -> dict[str, Any]:
		"""
		获取用户信息

		Args:
		    client: httpx 客户端
		    headers: 请求头
		    privacy_handler: 隐私处理器

		Returns:
		    dict[str, Any]: 用户信息字典
		"""
		try:
			response = await client.get(
				url=self.Config.URLs.USER_INFO,
				headers=headers,
				timeout=30,
			)

			# 认证失败需要向上层暴露稳定原因，才能只在访问令牌失效时刷新。
			# WAF 限流同样是 403，但属于上游故障，不能据此要求更换凭据。
			if response.status_code in (401, 403, 429):
				if self._is_waf_block_response(response):
					fault = self._mark_waf_blocked(f'HTTP {response.status_code}')
					return {
						'success': False,
						'error': fault.message,
						'reason': 'waf_rate_limited',
					}
				return {
					'success': False,
					'error': self._build_credential_error(f'HTTP {response.status_code}'),
					'reason': 'authentication_failed',
				}

			if response.status_code != 200:
				return {
					'success': False,
					'error': f'获取用户信息失败：HTTP {response.status_code}',
					'reason': 'http_error',
				}

			# JSON 解析失败
			try:
				data = response.json()
			except json.JSONDecodeError:
				if self._is_waf_block_response(response):
					fault = self._mark_waf_blocked(f'HTTP {response.status_code}')
					return {
						'success': False,
						'error': fault.message,
						'reason': 'waf_rate_limited',
					}

				# 未认证请求可能被重定向到登录页（HTTP 200 HTML），
				# 这不是有效用户信息，应触发后续的静默刷新/登录。
				return {
					'success': False,
					'error': self._build_credential_error('用户信息接口返回非 JSON 页面'),
					'reason': 'authentication_failed',
				}

			# API 响应失败
			return self._format_user_info_data(data, privacy_handler)

		except httpx.TimeoutException as exc:
			return {
				'success': False,
				'error': f'获取用户信息失败：请求超时（{type(exc).__name__}）',
				'reason': 'timeout',
			}

		except httpx.RequestError as exc:
			return {
				'success': False,
				'error': f'获取用户信息失败：网络错误（{type(exc).__name__}）',
				'reason': 'network_error',
			}

		except Exception as e:
			return {
				'success': False,
				'error': f'获取用户信息失败：{str(e)[:50]}...',
				'reason': 'unexpected_error',
			}

	def _classify_user_info_failure(self, message: str) -> str:
		lowered = message.lower()
		if any(marker in lowered for marker in self.Config.Authentication.ERROR_MARKERS):
			return 'authentication_failed'
		return 'api_error'

	def _build_credential_error(self, detail: str) -> str:
		"""
		把裸状态码或服务端文案包装成带处置动作的凭据失效说明

		Args:
		    detail: 触发判定的原始细节，如 `HTTP 401`、`未登录或登录已过期`

		Returns:
		    str: 通知与 summary 共用的可执行错误描述
		"""
		return f'账号凭据已失效（{detail}）：{self.Config.Authentication.ACTION_HINT}'

	@staticmethod
	def _extract_account_name(user_data: dict[str, Any]) -> str | None:
		"""仅从白名单字段提取名称，避免透传 `/api/user/self` 的敏感内容。"""
		for key in ('display_name', 'username'):
			value = user_data.get(key)
			if isinstance(value, str) and value.strip():
				return value.strip()
		return None

	@staticmethod
	def _parse_cookies(cookies_data) -> dict[str, str]:
		"""
		解析 cookies 数据

		Args:
		    cookies_data: cookies 数据（字符串或字典格式）

		Returns:
		    dict[str, str]: cookies 字典
		"""
		# 已经是字典格式
		if isinstance(cookies_data, dict):
			return cookies_data

		# 不是字符串格式
		if not isinstance(cookies_data, str):
			return {}

		# 解析字符串格式的 cookies
		cookies_dict = {}
		for cookie in cookies_data.split(';'):
			# cookie 格式不正确
			if '=' not in cookie:
				continue

			key, value = cookie.strip().split('=', 1)
			cookies_dict[key] = value

		return cookies_dict
