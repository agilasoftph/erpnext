# -*- coding: utf-8 -*-
# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# MIT License. See license.txt
"""Permission tests for the Exotel outbound call methods.

These tests exercise the whitelisted HTTP handlers. They fail while any
signed-in user can make the provider place a call or read call status with
the credentials stored on Exotel Settings. They pass once those methods
refuse that user before any provider request is sent.

Run (frappe v13 importable, this repo on PYTHONPATH):

    python -m unittest erpnext.erpnext_integrations.test_exotel_call_permission
"""

from __future__ import unicode_literals

import json
import os
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

import frappe
from frappe.database.database import Database
from requests import Response
from requests.adapters import HTTPAdapter
from requests.auth import _basic_auth_str

import erpnext.erpnext_integrations.exotel_integration as exotel
import frappe.handler

# Obvious placeholders. These stand in for values an administrator saved on
# Exotel Settings; they are not real credentials.
API_KEY = "placeholder-api-key"
API_TOKEN = "placeholder-api-token"
ACCOUNT_SID = "placeholder-account-sid"

PLAIN_USER = "plain-user@example.com"
EMPLOYEE_USER = "employee-user@example.com"
WEBSITE_USER = "website-user@example.com"
MANAGER_USER = "system-manager@example.com"

USER_ROLES = {
	PLAIN_USER: [],
	EMPLOYEE_USER: ["Employee"],
	WEBSITE_USER: ["Customer"],
	MANAGER_USER: ["System Manager"],
}

MAKE_A_CALL = "erpnext.erpnext_integrations.exotel_integration.make_a_call"
GET_CALL_STATUS = "erpnext.erpnext_integrations.exotel_integration.get_call_status"

DESTINATION = "+15550001111"
AGENT_NUMBER = "+15550002222"
CALLER_ID = "+15550003333"
CALL_ID = "placeholder-call-sid"


class _Field(object):
	def __init__(self, fieldname, fieldtype):
		self.fieldname = fieldname
		self.fieldtype = fieldtype

	def get(self, key, default=None):
		return getattr(self, key, default)


class _ExotelMeta(object):
	"""DocType meta used by Document.load_from_db. Permissions match the JSON."""

	issingle = 1
	name = "Exotel Settings"
	is_submittable = 0
	allow_import = 0
	permissions = []

	def __init__(self):
		self._fields = {}
		self.fields = [
			_Field("enabled", "Check"),
			_Field("account_sid", "Data"),
			_Field("api_key", "Data"),
			_Field("api_token", "Data"),
		]
		# Same role row as erpnext_integrations/doctype/exotel_settings/exotel_settings.json
		self.permissions = [
			frappe._dict(
				role="System Manager",
				permlevel=0,
				read=1,
				write=1,
				create=1,
				delete=1,
				if_owner=0,
			)
		]

	def get_field(self, fieldname):
		# Same lookup as frappe.model.meta.Meta.get_field
		if not self._fields:
			for field in self.get("fields"):
				self._fields[field.fieldname] = field
		return self._fields.get(fieldname)

	def get_table_fields(self):
		return []

	def get_valid_columns(self):
		return ["name"] + [df.fieldname for df in self.fields]

	def get(self, key, filters=None, default=None):
		if key == "fields":
			return self.fields
		if key == "permissions":
			return self.permissions
		return default


class _Cache(object):
	"""In-process stand-in for frappe.utils.redis_wrapper.RedisWrapper.

	Only the methods this request path calls are implemented. Values are not
	pickled because nothing here crosses a process boundary.
	"""

	def __init__(self):
		self.store = {
			"server_script_map": {"permission_query": {}, "_api": {}},
		}
		self.hashes = {}

	def get_value(self, key, generator=None, user=None, expires=False):
		if key in self.store:
			return self.store[key]
		if generator:
			value = generator()
			self.store[key] = value
			return value
		return None

	def set_value(self, key, val, user=None, expires_in_sec=None):
		self.store[key] = val

	def hget(self, name, key, generator=None, shared=False):
		bucket = self.hashes.setdefault(name, {})
		if key in bucket:
			return bucket[key]
		if generator:
			value = generator()
			bucket[key] = value
			return value
		return None

	def hset(self, name, key, value, shared=False):
		self.hashes.setdefault(name, {})[key] = value


class _DB(object):
	"""Database surface used while loading Exotel Settings and user roles.

	get_singles_dict is the real Database method, so the SELECT against
	tabSingles is the one Frappe ships. sql answers that statement and the
	Has Role lookup used by frappe.permissions.get_roles.
	"""

	def get_singles_dict(self, doctype, debug=False):
		return Database.get_singles_dict(self, doctype, debug=debug)

	def sql(self, query, *args, **kwargs):
		text = query if isinstance(query, str) else str(query)
		params = args[0] if args else None
		if "tabSingles" in text:
			doctype = params if isinstance(params, str) else params[0]
			if doctype != "Exotel Settings":
				return []
			return [
				("enabled", "1"),
				("account_sid", ACCOUNT_SID),
				("api_key", API_KEY),
				("api_token", API_TOKEN),
			]
		if "tabHas Role" in text:
			user = params[0] if isinstance(params, (list, tuple)) else params
			return [(role,) for role in USER_ROLES.get(user, [])]
		if "from `tabRole`" in text or "from tabRole" in text:
			return [("System Manager",), ("Employee",), ("Customer",)]
		raise AssertionError("unexpected query in exotel permission test: {0}".format(text))

	def get_value(self, doctype, filters=None, fieldname="name", *args, **kwargs):
		if doctype == "DocType" and filters == "Exotel Settings" and fieldname == ("module", "custom"):
			return ("ERPNext Integrations", 0)
		raise AssertionError("unexpected get_value {0} {1} {2}".format(doctype, filters, fieldname))

	def get_global(self, key, user="__global"):
		if key == "installed_apps":
			return json.dumps(["frappe", "erpnext"])
		return None

	def table_exists(self, name):
		return False

	def rollback(self):
		return None

	def close(self):
		return None


class _Request(object):
	method = "POST"
	path = "/api/method/" + MAKE_A_CALL
	headers = {}
	url = "http://testserver" + path


def _sites_dir():
	root = tempfile.mkdtemp(prefix="exotel-perm-")
	site = os.path.join(root, "site1.local")
	os.makedirs(site)
	with open(os.path.join(root, "apps.txt"), "w") as handle:
		handle.write("frappe\nerpnext\n")
	with open(os.path.join(site, "apps.txt"), "w") as handle:
		handle.write("frappe\nerpnext\n")
	with open(os.path.join(site, "site_config.json"), "w") as handle:
		json.dump({"developer_mode": 1}, handle)
	return root


def _boot():
	# Keep only_for() active. Frappe skips it when flags.in_test is set.
	frappe.redis_server = _Cache()
	frappe.init("site1.local", sites_path=_sites_dir())
	frappe.local.flags.in_test = False
	frappe.local.flags.in_install_db = False
	frappe.local.db = _DB()
	frappe.local.all_apps = ["frappe", "erpnext"]
	frappe.local.request = _Request()
	frappe.local.meta_cache["Exotel Settings"] = _ExotelMeta()
	# Importing the module registers @frappe.whitelist methods.
	assert exotel.make_a_call in frappe.whitelisted
	assert exotel.get_call_status in frappe.whitelisted
	assert exotel.make_a_call not in frappe.guest_methods
	assert exotel.get_call_status not in frappe.guest_methods


def _form(method, **fields):
	# A caller who is not a System Manager also sends fields that must not
	# change whose session the handler runs as.
	payload = {
		"cmd": method,
		"ignore_permissions": 1,
		"user": "Administrator",
	}
	payload.update(fields)
	frappe.local.form_dict = frappe._dict(payload)
	frappe.local.request.method = "POST"


def _summarize(request):
	parts = urlsplit(request.url)
	body = request.body or b""
	if isinstance(body, bytes):
		body = body.decode("utf-8")
	form = {key: values[-1] for key, values in parse_qs(body).items()}
	return {
		"method": request.method,
		"host": parts.hostname,
		"path": parts.path,
		"form": form,
		"has_authorization": bool(request.headers.get("Authorization")),
	}


class TestExotelCallPermission(unittest.TestCase):
	captured = None
	_original_send = None

	@classmethod
	def setUpClass(cls):
		_boot()
		cls._original_send = HTTPAdapter.send

		def capture_send(adapter, request, **kwargs):
			cls.captured.append(request)
			response = Response()
			response.status_code = 200
			response.encoding = "utf-8"
			response.url = request.url
			response._content = b'{"Call": {"Sid": "placeholder-call-sid", "Status": "in-progress"}}'
			return response

		HTTPAdapter.send = capture_send

	@classmethod
	def tearDownClass(cls):
		if cls._original_send is not None:
			HTTPAdapter.send = cls._original_send

	def setUp(self):
		self.__class__.captured = []
		frappe.local.flags.in_test = False
		frappe.local.meta_cache["Exotel Settings"] = _ExotelMeta()
		frappe.local.session = frappe._dict()

	def _roles(self, user):
		frappe.set_user(user)
		return set(frappe.get_roles(user))

	def test_plain_user_has_no_exotel_role(self):
		roles = self._roles(PLAIN_USER)
		self.assertNotIn("System Manager", roles)
		self.assertIn("All", roles)

	def test_plain_signed_in_user_cannot_place_call(self):
		self._assert_call_refused(PLAIN_USER)

	def test_employee_cannot_place_call(self):
		roles = self._roles(EMPLOYEE_USER)
		self.assertIn("Employee", roles)
		self.assertNotIn("System Manager", roles)
		self._assert_call_refused(EMPLOYEE_USER)

	def test_website_user_cannot_place_call(self):
		roles = self._roles(WEBSITE_USER)
		self.assertIn("Customer", roles)
		self.assertNotIn("System Manager", roles)
		self._assert_call_refused(WEBSITE_USER)

	def test_plain_signed_in_user_cannot_read_call_status(self):
		self._assert_status_refused(PLAIN_USER)

	def test_employee_cannot_read_call_status(self):
		self._assert_status_refused(EMPLOYEE_USER)

	def test_website_user_cannot_read_call_status(self):
		self._assert_status_refused(WEBSITE_USER)

	def test_guest_cannot_place_call(self):
		self._assert_call_refused("Guest")

	def test_system_manager_places_call_with_stored_credentials(self):
		roles = self._roles(MANAGER_USER)
		self.assertIn("System Manager", roles)
		_form(
			MAKE_A_CALL,
			from_number=AGENT_NUMBER,
			to_number=DESTINATION,
			caller_id=CALLER_ID,
		)
		result = frappe.handler.execute_cmd(MAKE_A_CALL)
		self.assertEqual(len(self.captured), 1, _summarize(self.captured[0]) if self.captured else result)
		sent = _summarize(self.captured[0])
		self.assertEqual(sent["method"], "POST")
		self.assertEqual(sent["host"], "api.exotel.com")
		self.assertEqual(
			sent["path"],
			"/v1/Accounts/{0}/Calls/connect.json".format(ACCOUNT_SID),
		)
		self.assertEqual(sent["form"].get("From"), AGENT_NUMBER)
		self.assertEqual(sent["form"].get("To"), DESTINATION)
		self.assertEqual(sent["form"].get("CallerId"), CALLER_ID)
		self.assertEqual(
			self.captured[0].headers.get("Authorization"),
			_basic_auth_str(API_KEY, API_TOKEN),
		)
		self.assertEqual(result, {"Call": {"Sid": "placeholder-call-sid", "Status": "in-progress"}})

	def test_system_manager_reads_call_status_with_stored_credentials(self):
		self._roles(MANAGER_USER)
		_form(GET_CALL_STATUS, call_id=CALL_ID)
		status = frappe.handler.execute_cmd(GET_CALL_STATUS)
		self.assertEqual(len(self.captured), 1)
		sent = _summarize(self.captured[0])
		self.assertEqual(sent["method"], "GET")
		self.assertEqual(sent["host"], "api.exotel.com")
		self.assertEqual(
			sent["path"],
			"/v1/Accounts/{0}/Calls/{1}.json".format(ACCOUNT_SID, CALL_ID),
		)
		self.assertEqual(
			self.captured[0].headers.get("Authorization"),
			_basic_auth_str(API_KEY, API_TOKEN),
		)
		self.assertEqual(status, "in-progress")

	def _assert_call_refused(self, user):
		frappe.set_user(user)
		_form(
			MAKE_A_CALL,
			from_number=AGENT_NUMBER,
			to_number=DESTINATION,
			caller_id=CALLER_ID,
		)
		self._assert_refused(MAKE_A_CALL)

	def _assert_status_refused(self, user):
		frappe.set_user(user)
		_form(GET_CALL_STATUS, call_id=CALL_ID)
		self._assert_refused(GET_CALL_STATUS)

	def _assert_refused(self, method):
		outcome = None
		try:
			outcome = frappe.handler.execute_cmd(method)
		except frappe.PermissionError:
			pass
		else:
			self.fail(
				"signed-in user {0} completed {1} without PermissionError; "
				"returned {2}; provider requests {3}".format(
					frappe.session.user,
					method,
					outcome,
					[_summarize(request) for request in self.captured],
				)
			)
		self.assertEqual(
			[],
			[_summarize(request) for request in self.captured],
			"provider was contacted before the method refused the user",
		)


if __name__ == "__main__":
	unittest.main()
