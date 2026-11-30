import json
import stat
from unittest.mock import MagicMock

import pytest

from scripts.refresh_anyrouter_credentials import (
	CredentialRefreshError,
	build_headers,
	is_waf_block_response,
	load_accounts,
	parse_auth_bundle,
	resolve_input_path,
	select_account_name,
	write_accounts_securely,
)


def test_resolve_input_path_from_anyrouter_section(tmp_path):
	accounts_path = tmp_path / 'accounts.json'
	env_path = tmp_path / '.env'
	env_path.write_text(f'[Anyrouter]\nANYROUTER_ACCOUNTS_FILE={accounts_path}\n', encoding='utf-8')

	assert resolve_input_path(None, env_path) == accounts_path.resolve()


def test_build_headers_uses_bearer_instead_of_legacy_user_header():
	headers = build_headers('access-token')

	assert headers['Authorization'] == 'Bearer access-token'
	assert 'new-api-user' not in headers


def test_parse_auth_bundle_requires_token_and_user_id():
	bundle = parse_auth_bundle({
		'success': True,
		'data': {
			'access_token': 'token',
			'access_expires_at': 1234567890,
			'user': {'id': 12345, 'username': 'test-user'},
		},
	})

	assert bundle['access_token'] == 'token'
	assert bundle['api_user'] == '12345'
	assert bundle['access_expires_at'] == 1234567890

	with pytest.raises(CredentialRefreshError, match='访问令牌或用户 ID'):
		parse_auth_bundle({'success': True, 'data': {'id': 12345}})


def test_waf_block_response_detection():
	blocked = MagicMock(status_code=403, text='Denied by http_ratelimit; RuleID: 21888958')
	auth_error = MagicMock(status_code=403, text='{"success":false,"message":"unauthorized"}')

	assert is_waf_block_response(blocked) is True
	assert is_waf_block_response(auth_error) is False
	assert is_waf_block_response(MagicMock(status_code=429, text='')) is True


def test_load_accounts_requires_login_credentials(tmp_path):
	path = tmp_path / 'accounts.json'
	path.write_text(json.dumps([{'username': 'test'}]), encoding='utf-8')

	with pytest.raises(CredentialRefreshError, match='缺少 username/password'):
		load_accounts(path)


@pytest.mark.parametrize(
	'user_data,fallback,expected',
	[
		({'display_name': ' Display ', 'username': 'user'}, 'fallback', 'Display'),
		({'display_name': '', 'username': ' user '}, 'fallback', 'user'),
		({}, ' fallback ', 'fallback'),
	],
)
def test_select_account_name(user_data, fallback, expected):
	assert select_account_name(user_data, fallback) == expected


def test_write_accounts_securely_uses_restricted_permissions(tmp_path):
	path = tmp_path / 'refreshed.json'
	accounts = [{'name': 'account', 'username': 'user', 'password': 'password'}]

	write_accounts_securely(path, accounts)

	assert json.loads(path.read_text(encoding='utf-8')) == accounts
	assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_write_accounts_securely_rejects_symlink(tmp_path):
	target = tmp_path / 'target.json'
	target.write_text('[]', encoding='utf-8')
	link = tmp_path / 'link.json'
	link.symlink_to(target)

	with pytest.raises(CredentialRefreshError, match='符号链接'):
		write_accounts_securely(link, [])
