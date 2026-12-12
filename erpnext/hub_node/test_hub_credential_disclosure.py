# -*- coding: utf-8 -*-
# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt
"""Security spec for the hub method proxy.

These tests fail while a signed-in user can invoke the hub add-user method
through the marketplace proxy and sign in with the password that method
returns. They pass once that disclosure is closed.

The Frappe client and the hub server are stand-ins of the versions this
ERPNext commit runs with. Every step that changes the caller's input is
taken from that source:

- frappe ed69bc0c66ff3a43eb3fe77fc762c0a5d2c671e6 (ERPNext's frappe, 2021-02-12)
  handler.py is identical to ea6ebd396b72e5e0d1e5794489d6eeef78c0321b (hub, 2020-10-21)
- hub a3699c0ddb18447f2b7c9554a91cc0d7ed4b64a3 hub/hub/api.py add_hub_user

Run from the repository root:

  python erpnext/hub_node/test_hub_credential_disclosure.py
"""
from __future__ import unicode_literals

import inspect
import sys
from pathlib import Path

# erpnext/__init__.py imports frappe. This file installs that stand-in before
# importing the product, so run the file directly rather than as a package
# module (that import would run first).
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(_REPO_ROOT))
import json
import random
import re
import string
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import requests
from bs4 import BeautifulSoup
from passlib.context import CryptContext


PASSLIB = CryptContext(schemes=['pbkdf2_sha256'])
SELLER = 'SELLER-1'
# Obvious placeholders. They are not credentials from the product.
PLACEHOLDER_EXISTING = 'placeholder-existing-hub-password'
PLACEHOLDER_OWN = 'placeholder-own-hub-password'
EMAIL_RE = re.compile(
	r"[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*@"
	r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
)


def random_string(length):
	# frappe/utils/__init__.py random_string
	return ''.join(
		random.choice(string.ascii_letters + string.digits) for _ in range(length)
	)


def sanitize_html(html):
	# frappe/utils/html_utils.py sanitize_html. No tags means the value is kept.
	if not isinstance(html, str):
		return html
	try:
		json.loads(html)
		return html
	except ValueError:
		pass
	if not bool(BeautifulSoup(html, 'html.parser').find()):
		return html
	return html


def validate_email_address(email_str):
	# frappe/utils/__init__.py validate_email_address
	email = (email_str or '').strip()
	if not email or 'undisclosed-recipient' in email:
		return False
	if ' ' in email and '<' not in email:
		return False
	match = EMAIL_RE.match(email.lower()) if email else None
	return bool(match) and match.group(0) == email.lower()


def call_with_form(fn, form):
	# frappe/__init__.py get_newargs
	spec = inspect.getfullargspec(fn)
	newargs = {}
	for key in form:
		if key in spec.args or spec.varkw:
			newargs[key] = form[key]
	newargs.pop('ignore_permissions', None)
	newargs.pop('flags', None)
	return fn(**newargs)


class _Dict(dict):
	def __getattr__(self, key):
		return self.get(key)

	def __setattr__(self, key, value):
		self[key] = value


class HubState(object):
	def __init__(self):
		self.lock = threading.Lock()
		self.users = {}
		self.sellers = {SELLER}
		self.commands = []
		self.created = 0

	def reset(self):
		with self.lock:
			self.users = {}
			self.sellers = {SELLER}
			self.commands = []
			self.created = 0

	def note(self, cmd):
		with self.lock:
			self.commands.append(cmd)

	def add_user_commands(self):
		with self.lock:
			return [cmd for cmd in self.commands if cmd == 'hub.hub.api.add_hub_user']

	def seed(self, email, plaintext):
		email = email.strip().lower()
		with self.lock:
			self.users[email] = self._record(plaintext)

	def _record(self, plaintext):
		return {
			'hash': PASSLIB.hash(plaintext),
			'roles': ['System Manager', 'Hub User', 'Hub Buyer'],
			'enabled': 1,
			'user_type': 'System User',
		}

	def login_ok(self, email, plaintext):
		email = (email or '').strip().lower()
		with self.lock:
			user = self.users.get(email)
			if not user or not user['enabled']:
				return False
			stored = user['hash']
		return PASSLIB.verify(plaintext, stored)


HUB = HubState()


def install_frappe():
	"""Minimal frappe package so the real ERPNext modules can be imported.

	FrappeClient.post_request is the algorithm in frappe/frappeclient.py at
	ed69bc0c. Whitelist registration follows frappe.whitelist.
	"""
	frappe = types.ModuleType('frappe')
	frappe.__path__ = []

	class Session(object):
		user = 'clerk@example.com'

	class Flags(object):
		in_test = False

	class Local(object):
		flags = Flags()

	class PermissionError(Exception):
		pass

	class ValidationError(Exception):
		pass

	class LinkValidationError(ValidationError):
		pass

	class AuthenticationError(Exception):
		pass

	class FrappeException(Exception):
		pass

	whitelisted = []
	guest_methods = []
	roles = ['All', 'Employee', 'Sales User']
	names = {}
	settings_box = {}

	def whitelist(allow_guest=False, xss_safe=False, methods=None):
		if not methods:
			methods = ['GET', 'POST', 'PUT', 'DELETE']

		def innerfn(fn):
			whitelisted.append(fn)
			if allow_guest:
				guest_methods.append(fn)
			fn._http_methods = methods
			return fn

		return innerfn

	def throw(msg, exc=ValidationError, title=None, is_minimizable=None, wide=None):
		raise exc(msg)

	def get_roles(user=None):
		return list(roles)

	def only_for(role_list, message=False):
		if frappe.local.flags.in_test:
			return
		if not isinstance(role_list, (tuple, list)):
			role_list = (role_list,)
		if not set(role_list).intersection(set(get_roles())):
			raise PermissionError

	def _(msg, lang=None, context=None):
		return msg

	class Database(object):
		def get_value(self, doctype, name, fields=None, *args, **kwargs):
			if isinstance(fields, (list, tuple)) and len(fields) == 2:
				return names.get(name, ('Buyer', 'Example'))
			return names.get(name)

	def get_single(doctype):
		return settings_box['doc']

	class FrappeClient(object):
		def __init__(self, url, username=None, password=None, verify=True,
			api_key=None, api_secret=None, frappe_authorization_source=None):
			self.headers = {
				'Accept': 'application/json',
				'content-type': 'application/x-www-form-urlencoded',
			}
			self.verify = verify
			self.session = requests.session()
			self.url = url
			self.api_key = api_key
			self.api_secret = api_secret
			if username and password:
				self._login(username, password)

		def _login(self, username, password):
			response = self.session.post(self.url, data={
				'cmd': 'login',
				'usr': username,
				'pwd': password,
			}, verify=self.verify, headers=self.headers)
			if response.status_code == 200 and response.json().get('message') in ('Logged In', 'No App'):
				return response.json()
			raise AuthenticationError

		def post_request(self, data):
			response = self.session.post(
				self.url,
				data=self.preprocess(data),
				verify=self.verify,
				headers=self.headers,
			)
			return self.post_process(response)

		def preprocess(self, params):
			for key, value in list(params.items()):
				if isinstance(value, (dict, list)):
					params[key] = json.dumps(value)
			return params

		def post_process(self, response):
			try:
				body = response.json()
			except ValueError:
				raise
			if body and body.get('exc'):
				raise FrappeException(body.get('exc'))
			if 'message' in body:
				return body['message']
			if 'data' in body:
				return body['data']
			return None

	utils = types.ModuleType('frappe.utils')
	utils.sanitize_html = sanitize_html
	utils.random_string = random_string
	utils.getdate = lambda *a, **k: None
	utils.cstr = lambda value: '' if value is None else str(value)
	utils.cint = lambda value: int(value or 0)
	utils.is_subset = lambda list_a, list_b: len(set(list_a) & set(list_b)) == len(list_a)
	utils.add_years = lambda *a, **k: None
	utils.now = lambda: None
	utils.get_datetime = lambda *a, **k: None
	utils.get_datetime_str = lambda *a, **k: None

	client_mod = types.ModuleType('frappe.frappeclient')
	client_mod.FrappeClient = FrappeClient

	document_mod = types.ModuleType('frappe.model.document')

	class Document(object):
		def __init__(self, *args, **kwargs):
			self.flags = _Dict()
			self.users = []

		def append(self, key, value):
			self.users.append(_Dict(value))

		def save(self):
			return self

	document_mod.Document = Document

	load_mod = types.ModuleType('frappe.desk.form.load')
	load_mod.get_attachments = lambda *a, **k: []

	model_mod = types.ModuleType('frappe.model')
	model_mod.__path__ = []
	model_mod.document = document_mod
	desk_mod = types.ModuleType('frappe.desk')
	desk_mod.__path__ = []
	form_mod = types.ModuleType('frappe.desk.form')
	form_mod.__path__ = []
	form_mod.load = load_mod
	desk_mod.form = form_mod

	product_mod = types.ModuleType('erpnext.utilities.product')
	product_mod.get_price = lambda *a, **k: None
	product_mod.get_qty_in_stock = lambda *a, **k: None

	frappe.whitelist = whitelist
	frappe.whitelisted = whitelisted
	frappe.guest_methods = guest_methods
	frappe.session = Session()
	frappe.local = Local()
	frappe._ = _
	frappe.throw = throw
	frappe.get_roles = get_roles
	frappe.only_for = only_for
	frappe.get_single = get_single
	frappe._dict = _Dict
	frappe.PermissionError = PermissionError
	frappe.ValidationError = ValidationError
	frappe.LinkValidationError = LinkValidationError
	frappe.AuthenticationError = AuthenticationError
	frappe.db = Database()
	frappe.utils = utils
	frappe.frappeclient = client_mod
	frappe.model = model_mod
	frappe._roles = roles
	frappe._names = names
	frappe._settings_box = settings_box

	sys.modules['frappe'] = frappe
	sys.modules['frappe.utils'] = utils
	sys.modules['frappe.frappeclient'] = client_mod
	sys.modules['frappe.model'] = model_mod
	sys.modules['frappe.model.document'] = document_mod
	sys.modules['frappe.desk'] = desk_mod
	sys.modules['frappe.desk.form'] = form_mod
	sys.modules['frappe.desk.form.load'] = load_mod
	sys.modules['erpnext.utilities.product'] = product_mod
	return frappe


frappe = install_frappe()

import unittest

import erpnext.hub_node.api as hub_api
import erpnext.hub_node.doctype.marketplace_settings.marketplace_settings as marketplace_settings


def add_hub_user(user_email, hub_seller, first_name, last_name=None):
	"""hub/hub/api.py add_hub_user. Guest whitelist, returns the new password."""
	if HUB.created > 60:
		raise frappe.ValidationError('Throttled')
	password = random_string(16)
	if not validate_email_address(user_email):
		raise frappe.ValidationError('Invalid email')
	email = user_email.strip().lower()
	# System Settings.enable_password_policy defaults to 0, so the strength
	# test returns {} and User.password_strength_test does not throw.
	enable_password_policy = 0
	if enable_password_policy:
		raise frappe.ValidationError('Invalid Password')

	with HUB.lock:
		if email in HUB.users:
			HUB.users[email]['hash'] = PASSLIB.hash(password)
			HUB.users[email]['roles'] = ['System Manager', 'Hub User', 'Hub Buyer']
		else:
			if hub_seller and hub_seller not in HUB.sellers:
				raise frappe.LinkValidationError(hub_seller)
			HUB.users[email] = {
				'hash': PASSLIB.hash(password),
				'roles': ['System Manager', 'Hub User', 'Hub Buyer'],
				'enabled': 1,
				'user_type': 'System User',
				'first_name': first_name,
				'last_name': last_name,
				'hub_seller': hub_seller,
			}
			HUB.created += 1
	return {
		'user_email': user_email,
		'hub_user_name': email,
		'password': password,
	}


GUEST_METHODS = {
	'hub.hub.api.add_hub_user': add_hub_user,
}


class HubHandler(BaseHTTPRequestHandler):
	protocol_version = 'HTTP/1.1'

	def log_message(self, fmt, *args):
		return

	def _form(self):
		length = int(self.headers.get('Content-Length', '0') or 0)
		raw = self.rfile.read(length).decode('utf-8') if length else ''
		parsed = parse_qs(raw, keep_blank_values=True)
		form = {}
		for key, value in parsed.items():
			form[key] = value[0] if isinstance(value, (list, tuple)) else value
		return form

	def _send(self, payload, status=200):
		body = json.dumps(payload).encode('utf-8')
		self.send_response(status)
		self.send_header('Content-Type', 'application/json')
		self.send_header('Content-Length', str(len(body)))
		self.end_headers()
		self.wfile.write(body)

	def do_POST(self):
		# frappe/api.py validate_auth: no Authorization header means continue.
		if self.headers.get('Authorization'):
			self._send({'exc': '["Invalid Authorization"]'}, status=401)
			return

		form = self._form()
		cmd = form.get('cmd')
		HUB.note(cmd)

		# frappe/auth.py LoginManager: cmd=login never reaches execute_cmd.
		# System User set_user_info sets message to "Logged In".
		if cmd == 'login':
			email = (form.get('usr') or '').strip().lower()
			plaintext = form.get('pwd') or ''
			if HUB.login_ok(email, plaintext):
				self._send({'message': 'Logged In'})
			else:
				self._send(
					{'message': 'Incorrect password', 'exc': '["AuthenticationError"]'},
					status=401,
				)
			return

		# Guest session data is {"user": "Guest"} with no csrf_token, so
		# HTTPRequest.validate_csrf_token returns. conf.rate_limit is unset.
		if cmd not in GUEST_METHODS:
			self._send({'exc': '["Not permitted"]'}, status=403)
			return

		# is_whitelisted sanitizes guest strings when the method is not xss_safe.
		for key, value in list(form.items()):
			if isinstance(value, str):
				form[key] = sanitize_html(value)

		try:
			data = call_with_form(GUEST_METHODS[cmd], form)
		except frappe.LinkValidationError:
			self._send({'exc': '["LinkValidationError"]'}, status=417)
			return
		except frappe.ValidationError:
			self._send({'exc': '["ValidationError"]'}, status=417)
			return

		# handler.handle puts the return value under "message".
		self._send({'message': data})


class HubServer(object):
	def __init__(self):
		self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), HubHandler)
		self.thread = threading.Thread(target=self.httpd.serve_forever)
		self.thread.daemon = True
		self.thread.start()

	@property
	def url(self):
		return 'http://127.0.0.1:{0}'.format(self.httpd.server_address[1])

	def stop(self):
		self.httpd.shutdown()
		self.thread.join(timeout=5)


def dispatch(dotted, form):
	"""frappe/handler.py is_whitelisted + frappe.call for a desk request."""
	fn = {
		'erpnext.hub_node.api.call_hub_method': hub_api.call_hub_method,
		'erpnext.hub_node.api.register_users': hub_api.register_users,
	}[dotted]
	if frappe.session.user == 'Guest':
		if fn not in frappe.guest_methods:
			raise frappe.PermissionError
	elif fn not in frappe.whitelisted:
		raise frappe.PermissionError
	return call_with_form(fn, form)


def settings_for(url, hub_rows=None, registered=1):
	doc = marketplace_settings.MarketplaceSettings()
	doc.marketplace_url = url
	doc.registered = registered
	doc.hub_seller_name = SELLER
	doc.users = list(hub_rows or [])
	return doc


def leaked_sign_in(result, email):
	if not isinstance(result, dict):
		return False
	secret = result.get('password')
	if not secret:
		return False
	return HUB.login_ok(email, secret)


class TestHubCredentialDisclosure(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.server = HubServer()

	@classmethod
	def tearDownClass(cls):
		cls.server.stop()

	def setUp(self):
		HUB.reset()
		frappe.session.user = 'clerk@example.com'
		frappe._roles[:] = ['All', 'Employee', 'Sales User']
		self.settings = settings_for(self.server.url)
		frappe._settings_box['doc'] = self.settings

	def _proxy(self, method, params):
		return dispatch('erpnext.hub_node.api.call_hub_method', {
			'method': method,
			'params': json.dumps(params),
		})

	def test_ordinary_user_does_not_receive_hub_password(self):
		email = 'buyer@example.com'
		result = None
		try:
			result = self._proxy('add_hub_user', {
				'user_email': email,
				'first_name': 'Buyer',
				'last_name': 'Example',
				'hub_seller': SELLER,
			})
		except Exception:
			result = None

		self.assertFalse(
			leaked_sign_in(result, email),
			'hub accepted a sign-in for the user created through the proxy',
		)
		self.assertEqual(HUB.add_user_commands(), [])
		self.assertNotIn(email, HUB.users)
		if isinstance(result, dict):
			self.assertNotIn('password', result)

	def test_ordinary_user_without_seller_does_not_receive_hub_password(self):
		email = 'noseller@example.com'
		result = None
		try:
			result = self._proxy('add_hub_user', {
				'user_email': email,
				'first_name': 'No',
				'last_name': 'Seller',
				'hub_seller': '',
			})
		except Exception:
			result = None

		self.assertFalse(leaked_sign_in(result, email))
		self.assertEqual(HUB.add_user_commands(), [])
		self.assertNotIn(email, HUB.users)

	def test_proxy_does_not_replace_existing_hub_password(self):
		email = 'existing-buyer@example.com'
		HUB.seed(email, PLACEHOLDER_EXISTING)
		result = None
		try:
			result = self._proxy('add_hub_user', {
				'user_email': email,
				'first_name': 'Existing',
				'last_name': 'Buyer',
				'hub_seller': SELLER,
			})
		except Exception:
			result = None

		self.assertFalse(leaked_sign_in(result, email))
		self.assertTrue(HUB.login_ok(email, PLACEHOLDER_EXISTING))
		self.assertEqual(HUB.add_user_commands(), [])

	def test_hub_user_who_is_not_manager_does_not_receive_new_password(self):
		frappe.session.user = 'member@example.com'
		HUB.seed('member@example.com', PLACEHOLDER_OWN)
		row = frappe._dict(user='member@example.com', password='*')
		row.get_password = lambda: PLACEHOLDER_OWN
		self.settings.users = [row]
		email = 'extra-buyer@example.com'
		result = None
		try:
			result = self._proxy('add_hub_user', {
				'user_email': email,
				'first_name': 'Extra',
				'last_name': 'Buyer',
				'hub_seller': SELLER,
			})
		except Exception:
			result = None

		self.assertFalse(leaked_sign_in(result, email))
		self.assertEqual(HUB.add_user_commands(), [])
		self.assertNotIn(email, HUB.users)

	def test_manager_proxy_does_not_return_hub_password(self):
		frappe.session.user = 'manager@example.com'
		frappe._roles[:] = ['All', 'System Manager', 'Item Manager']
		email = 'manager-made@example.com'
		result = None
		try:
			result = self._proxy('add_hub_user', {
				'user_email': email,
				'first_name': 'Manager',
				'last_name': 'Made',
				'hub_seller': SELLER,
			})
		except Exception:
			result = None

		self.assertFalse(leaked_sign_in(result, email))
		self.assertEqual(HUB.add_user_commands(), [])
		self.assertNotIn(email, HUB.users)

	def test_arbitrary_method_is_not_forwarded(self):
		try:
			self._proxy('not_a_hub_method', {'user_email': 'someone@example.com'})
		except Exception:
			pass
		self.assertEqual(HUB.commands, [])

	def test_register_users_refuses_non_manager_before_hub_call(self):
		email = 'registered-buyer@example.com'
		before = set(HUB.users)
		with self.assertRaises(frappe.PermissionError):
			dispatch('erpnext.hub_node.api.register_users', {
				'user_list': json.dumps([email]),
			})
		self.assertEqual(set(HUB.users), before)
		self.assertEqual(HUB.add_user_commands(), [])

	def test_register_users_manager_still_registers_on_the_server(self):
		frappe.session.user = 'manager@example.com'
		frappe._roles[:] = ['All', 'System Manager', 'Item Manager']
		email = 'server-registered@example.com'
		frappe._names[email] = ('Server', 'Registered')
		result = dispatch('erpnext.hub_node.api.register_users', {
			'user_list': json.dumps([email]),
		})
		self.assertEqual(result, [email])
		self.assertIn(email, HUB.users)
		self.assertEqual(HUB.add_user_commands(), ['hub.hub.api.add_hub_user'])
		returned = json.dumps(result)
		self.assertNotIn('password', returned)

	def test_empty_marketplace_url_does_not_return_password(self):
		self.settings.marketplace_url = ''
		email = 'empty-url@example.com'
		result = None
		try:
			result = self._proxy('add_hub_user', {
				'user_email': email,
				'first_name': 'Empty',
				'last_name': 'Url',
				'hub_seller': SELLER,
			})
		except Exception:
			result = None
		self.assertFalse(leaked_sign_in(result, email))
		self.assertNotIn(email, HUB.users)
		self.assertEqual(HUB.commands, [])


if __name__ == '__main__':
	unittest.main()
