# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Bounds for leave-without-pay queries on a salary slip date range.

Payroll Settings defaults `payroll_based_on` to Leave. Counting that leave
issues one `tabLeave Application` query per day in the caller-supplied span.
These tests fail while that loop is reachable and pass once a span longer
than one monthly payroll period is rejected before any of those queries, and
a normal month uses a single overlapping query.

Run from the erpnext app root, with this app and the matching Frappe app on
PYTHONPATH (bench already provides that):

    python -m unittest erpnext.payroll.doctype.salary_slip.test_unbounded_leave_queries

The attendance-based working-day path is not this bug: it loads attendance
once for the whole span. It is not covered here.
"""

from __future__ import unicode_literals

import datetime
import inspect
import json
import os
import unittest
from io import BytesIO

# Frappe 13 calls inspect.getargspec. CPython 3.12 removed it; the fallback in
# frappe.call already uses getfullargspec when getargspec raises ValueError.
if not hasattr(inspect, "getargspec"):
	def _getargspec(func):
		spec = inspect.getfullargspec(func)
		return spec.args, spec.varargs, spec.varkw, spec.defaults
	inspect.getargspec = _getargspec

import frappe
from frappe.app import make_form_dict
from frappe.exceptions import ValidationError
from frappe.handler import execute_cmd, validate_auth
from werkzeug.wrappers import Request

import erpnext
from erpnext.payroll.doctype.salary_slip.salary_slip import SalarySlip


LONG_START = "2010-01-01"
LONG_END = "2019-12-31"
MONTH_START = "2020-02-01"
MONTH_END = "2020-02-28"
EMPLOYEE_USER = "employee@example.com"
HR_USER = "hr.user@example.com"
EMPLOYEE_ID = "EMP-0001"
STRUCTURE = "STC-LEAVE-BOUND"


class _Cache(object):
	"""In-memory stand-in for frappe.utils.redis_wrapper.RedisWrapper.

	Matches the empty-cache path: a miss calls the generator the framework
	passes in (role lookup, hooks). Values are not read from a server.
	"""

	def __init__(self):
		self.store = {}
		self.hashes = {}

	def get_value(self, key, generator=None, user=None, expires=False):
		if key not in self.store:
			self.store[key] = generator() if generator else None
		return self.store[key]

	def set_value(self, key, val, user=None, expires_in_sec=None):
		self.store[key] = val

	def hget(self, name, key, generator=None, shared=False):
		bucket = self.hashes.setdefault(name, {})
		if key not in bucket:
			bucket[key] = generator() if generator else None
		return bucket[key]

	def hset(self, name, key, value, shared=False):
		self.hashes.setdefault(name, {})[key] = value

	def hdel(self, name, key, shared=False):
		self.hashes.get(name, {}).pop(key, None)

	def delete_value(self, keys, user=None, make_keys=True, shared=False):
		if not isinstance(keys, (list, tuple)):
			keys = (keys,)
		for key in keys:
			self.store.pop(key, None)


class _DB(object):
	"""Records leave-application queries and serves the rows this path reads."""

	SQLError = Exception
	TableMissingError = Exception

	def __init__(self):
		self.leave_queries = 0
		self.queries = []
		self.roles = {}
		self.user_permissions = None
		self.singles = {
			("Payroll Settings", "payroll_based_on"): "Leave",
			("Payroll Settings", "include_holidays_in_total_working_days"): "0",
			("Payroll Settings", "daily_wages_fraction_for_half_day"): "0.5",
			("Payroll Settings", "consider_unmarked_attendance_as"): "Present",
			("Payroll Settings", "disable_rounded_total"): "0",
			("Payroll Settings", "max_working_hours_against_timesheet"): None,
			("System Settings", "apply_strict_user_permissions"): "0",
		}
		self.docs = {
			("Salary Structure", STRUCTURE): {
				"doctype": "Salary Structure",
				"name": STRUCTURE,
				"idx": 0,
				"owner": "Administrator",
				"salary_slip_based_on_timesheet": 0,
				"payroll_frequency": "Monthly",
				"currency": "USD",
				"is_active": "Yes",
				"docstatus": 1,
				"modified": "2021-01-01 00:00:00.000000",
			},
			("Employee", EMPLOYEE_ID): {
				"doctype": "Employee",
				"name": EMPLOYEE_ID,
				"idx": 0,
				"owner": "Administrator",
				"employee_name": "Employee One",
				"holiday_list": "Standard Holiday List",
				"company": "Wind Power LLC",
				"status": "Active",
				"date_of_joining": datetime.date(2009, 1, 1),
				"relieving_date": None,
				"docstatus": 0,
			},
		}

	def reset_counts(self):
		self.leave_queries = 0
		self.queries = []

	def sql(self, query, values=(), *args, **kwargs):
		text = query if isinstance(query, str) else str(query)
		self.queries.append(text)
		if "tabLeave Application" in text:
			self.leave_queries += 1
			return []
		if "tabHas Role" in text:
			user = values[0] if values else None
			return [(role,) for role in self.roles.get(user, [])]
		if "tabHoliday" in text:
			return []
		return []

	def sql_list(self, query, values=(), *args, **kwargs):
		rows = self.sql(query, values, *args, **kwargs)
		return [row[0] for row in rows] if rows else []

	def get_value(self, doctype, filters=None, fieldname="name", ignore=None,
			as_dict=False, debug=False, order_by=None, cache=False, for_update=False):
		if doctype == "DocType":
			module = _doctype_module(filters)
			if isinstance(fieldname, (list, tuple)):
				return (module, 0)
			return module

		if filters is None or filters == doctype:
			return self._single(doctype, fieldname, as_dict)

		doc = self.docs.get((doctype, filters))
		if not doc:
			return None
		return self._pick(doc, fieldname, as_dict)

	def get_values(self, doctype, filters=None, fieldname="name", ignore=None,
			as_dict=False, debug=False, order_by=None, update=None, cache=False,
			for_update=False):
		return []

	def get_single_value(self, doctype, fieldname, cache=False):
		return self.singles.get((doctype, fieldname))

	def get_global(self, key):
		if key == "installed_apps":
			return json.dumps(["frappe", "erpnext"])
		return None

	def get_all(self, *args, **kwargs):
		return []

	def rollback(self):
		return None

	def commit(self):
		return None

	def is_table_missing(self, e):
		return False

	def get_table_columns(self, doctype):
		return _get_meta(doctype).get_valid_columns()

	def table_exists(self, doctype):
		return True

	def _single(self, doctype, fieldname, as_dict):
		if isinstance(fieldname, (list, tuple)):
			picked = {name: self.singles.get((doctype, name)) for name in fieldname}
			return frappe._dict(picked) if as_dict else tuple(picked[name] for name in fieldname)
		return self.singles.get((doctype, fieldname))

	def _pick(self, doc, fieldname, as_dict):
		if fieldname == "*":
			return frappe._dict(doc)
		if isinstance(fieldname, (list, tuple)):
			picked = {name: doc.get(name) for name in fieldname}
			return frappe._dict(picked) if as_dict else tuple(picked[name] for name in fieldname)
		return doc.get(fieldname)


class _Meta(object):
	"""DocType metadata loaded from the app's JSON, not from a database."""

	def __init__(self, doc):
		self.name = doc.get("name")
		self.issingle = doc.get("issingle") or 0
		self.is_submittable = doc.get("is_submittable") or 0
		self.allow_import = doc.get("allow_import") or 0
		self.permissions = [frappe._dict(row) for row in doc.get("permissions") or []]
		self.fields = [frappe._dict(row) for row in doc.get("fields") or []]
		self._by_name = {}
		for field in self.fields:
			if field.get("fieldname"):
				self._by_name[field.fieldname] = field

	def get_field(self, fieldname):
		return self._by_name.get(fieldname)

	def has_field(self, fieldname):
		return True if self.get_field(fieldname) else False

	def get_valid_columns(self):
		from frappe.model import default_fields
		columns = list(default_fields)
		for field in self.fields:
			if field.get("fieldname") and field.fieldname not in columns:
				columns.append(field.fieldname)
		return columns

	def get_table_fields(self):
		from frappe.model import table_fields
		return [field for field in self.fields if field.fieldtype in table_fields]

	def get_link_fields(self):
		return [field for field in self.fields
			if field.fieldtype == "Link" and field.options != "[Select]"]

	def get(self, key, filters=None):
		if key == "fields":
			rows = self.fields
		elif key == "permissions":
			rows = self.permissions
		else:
			return None
		if not filters:
			return rows
		matched = []
		for row in rows:
			if _filters_match(row, filters):
				matched.append(row)
		return matched


def _filters_match(row, filters):
	for key, expected in filters.items():
		actual = row.get(key)
		if isinstance(expected, (list, tuple)) and expected and expected[0] == "in":
			if actual not in expected[1]:
				return False
		elif isinstance(expected, (list, tuple)) and expected and expected[0] == "!=":
			if actual == expected[1]:
				return False
		elif actual != expected:
			return False
	return True


_META_CACHE = {}
_MODULE_OF = {}


def _doctype_module(doctype):
	if doctype not in _MODULE_OF:
		_load_doctype_json(doctype)
	return _MODULE_OF.get(doctype, "Core")


def _load_doctype_json(doctype):
	scrubbed = frappe.scrub(doctype)
	roots = [
		os.path.dirname(erpnext.__file__),
		os.path.dirname(frappe.__file__),
	]
	for root in roots:
		for dirpath, _dirnames, filenames in os.walk(root):
			if scrubbed + ".json" not in filenames:
				continue
			path = os.path.join(dirpath, scrubbed + ".json")
			with open(path, "r") as handle:
				data = json.load(handle)
			if data.get("name") != doctype or data.get("doctype") not in (None, "DocType"):
				# Child fixtures and number cards share file names. Keep DocTypes.
				if data.get("doctype") and data.get("doctype") != "DocType":
					continue
			if data.get("name") != doctype:
				continue
			_MODULE_OF[doctype] = data.get("module") or "Core"
			_META_CACHE[doctype] = _Meta(data)
			return
	_MODULE_OF[doctype] = "Core"
	_META_CACHE[doctype] = _Meta({"name": doctype, "fields": [], "permissions": []})


def _get_meta(doctype, cached=True):
	if doctype not in _META_CACHE:
		_load_doctype_json(doctype)
	return _META_CACHE[doctype]


def _install_module_map():
	module_app = {}
	app_modules = {}
	for app in ("frappe", "erpnext"):
		package = frappe if app == "frappe" else erpnext
		module_file = os.path.join(os.path.dirname(package.__file__), "modules.txt")
		app_modules[app] = []
		with open(module_file, "r") as handle:
			for line in handle:
				name = line.strip()
				if not name or name.startswith("#"):
					continue
				key = frappe.scrub(name)
				module_app[key] = app
				app_modules[app].append(key)
	frappe.local.module_app = module_app
	frappe.local.app_modules = app_modules


def _boot(db, cache):
	frappe.local.site = "leave-query-test"
	frappe.local.sites_path = "/tmp"
	frappe.local.site_path = "/tmp/leave-query-test"
	frappe.local.conf = frappe._dict(db_name="leave_query_test", developer_mode=0)
	frappe.local.flags = frappe._dict({
		"mute_messages": True,
		"in_install_db": False,
		"in_install": False,
		"in_test": True,
		"currently_saving": [],
		"rollback_on_exception": False,
	})
	frappe.local.db = db
	frappe.cache = lambda: cache
	frappe.local.cache = {}
	frappe.local.meta_cache = {}
	frappe.local.document_cache = {}
	frappe.local.role_permissions = {}
	frappe.local.valid_columns = {}
	frappe.local.system_settings = frappe._dict()
	frappe.local.form_dict = frappe._dict()
	frappe.local.response = frappe._dict(docs=[])
	frappe.local.session = frappe._dict(user=EMPLOYEE_USER)
	frappe.local.request = None
	frappe.local.lang = "en"
	frappe.local.error_log = []
	frappe.local.message_log = []
	frappe.local.debug_log = []
	frappe.local.dev_server = 0
	frappe.local.initialised = True
	frappe.local.all_apps = ["frappe", "erpnext"]
	# A site with no Server Script rows. get_server_script_map returns this
	# shape and does not replace the whitelisted method.
	cache.set_value("server_script_map", {"permission_query": {}})
	_install_module_map()
	import frappe.model.meta as meta_module
	meta_module.get_meta = _get_meta
	frappe.get_meta = _get_meta
	# Controller lookup is cached per site. Drop it so each test loads classes.
	frappe.controllers[frappe.local.site] = {}


def _request(method, payload):
	raw = json.dumps(payload).encode("utf-8")
	environ = {
		"REQUEST_METHOD": "POST",
		"PATH_INFO": "/api/method/" + method,
		"CONTENT_TYPE": "application/json",
		"CONTENT_LENGTH": str(len(raw)),
		"wsgi.input": BytesIO(raw),
		"SERVER_NAME": "localhost",
		"SERVER_PORT": "80",
		"wsgi.url_scheme": "http",
	}
	return Request(environ)


def _slip_dict(start, end, **extra):
	data = {
		"doctype": "Salary Slip",
		"__islocal": 1,
		"employee": EMPLOYEE_ID,
		"start_date": start,
		"end_date": end,
		"salary_slip_based_on_timesheet": 0,
		"payroll_frequency": "Monthly",
		"docstatus": 0,
	}
	data.update(extra)
	return data


class TestUnboundedLeaveQueries(unittest.TestCase):
	def setUp(self):
		self.db = _DB()
		self.cache = _Cache()
		_boot(self.db, self.cache)
		self.db.roles = {
			EMPLOYEE_USER: ["Employee"],
			HR_USER: ["HR User"],
		}

	def _as_user(self, user, user_permissions=None):
		frappe.local.session.user = user
		frappe.local.role_permissions = {}
		# Drop cached roles so the real get_roles query runs against _DB.sql.
		self.cache.hdel("roles", user)
		if user_permissions is None:
			# No User Permission rows: has_user_permission returns True.
			self.cache.hset("user_permissions", user, frappe._dict())
		else:
			self.cache.hset("user_permissions", user, frappe._dict(user_permissions))

	def _call_method(self, method, payload, user):
		self.db.reset_counts()
		self._as_user(user, self._user_permissions)
		request = _request(method, payload)
		frappe.local.request = request
		# Real JSON body parsing from frappe.app.make_form_dict.
		make_form_dict(request)
		frappe.local.form_dict.cmd = method
		validate_auth()
		return execute_cmd(method)

	def _assert_long_span_rejected(self, callback):
		self.db.reset_counts()
		rejected = None
		other = None
		try:
			callback()
		except ValidationError as exc:
			rejected = exc
		except Exception as exc:
			other = exc
		self.assertEqual(
			self.db.leave_queries,
			0,
			"leave queries ran before the span was rejected: %s" % self.db.leave_queries,
		)
		self.assertIsNone(
			other,
			"call failed (%s: %s) with %s leave queries"
			% (type(other).__name__ if other else "", other, self.db.leave_queries),
		)
		self.assertIsNotNone(
			rejected,
			"a %s to %s span must be rejected before leave queries; "
			"leave queries issued: %s" % (LONG_START, LONG_END, self.db.leave_queries),
		)

	def _assert_month_is_one_query(self, callback):
		self.db.reset_counts()
		try:
			callback()
		except ValidationError as exc:
			self.fail("a single monthly span was rejected: %s" % exc)
		except Exception:
			# Later salary math may still fail for lack of components. The
			# leave lookup itself must already have been a single query.
			pass
		self.assertLessEqual(
			self.db.leave_queries,
			1,
			"one month issued %s leave queries" % self.db.leave_queries,
		)

	def test_working_days_rejects_multi_year_span_before_leave_queries(self):
		slip = frappe.get_doc(_slip_dict(LONG_START, LONG_END))
		self._assert_long_span_rejected(lambda: slip.get_working_days_details())

	def test_working_days_counts_one_month_with_one_leave_query(self):
		slip = frappe.get_doc(_slip_dict(MONTH_START, MONTH_END))
		self._assert_month_is_one_query(lambda: slip.get_working_days_details())

	def test_process_salary_structure_rejects_multi_year_span(self):
		slip = frappe.get_doc(_slip_dict(LONG_START, LONG_END))
		self._assert_long_span_rejected(
			lambda: slip.process_salary_structure(for_preview=0))

	def test_process_salary_based_on_working_days_rejects_multi_year_span(self):
		slip = frappe.get_doc(_slip_dict(LONG_START, LONG_END))
		self._assert_long_span_rejected(slip.process_salary_based_on_working_days)

	def test_validate_rejects_multi_year_span(self):
		slip = frappe.get_doc(_slip_dict(LONG_START, LONG_END))
		self._assert_long_span_rejected(slip.validate)

	def test_employee_runserverobj_reaches_leave_loop_on_every_shared_method(self):
		"""An Employee-role user has read on Salary Slip and no create right.

		runserverobj only checks read, then calls the named controller method.
		"""
		self._user_permissions = frappe._dict()
		methods = (
			"get_working_days_details",
			"process_salary_structure",
			"process_salary_based_on_working_days",
			"validate",
		)
		for method in methods:
			payload = {
				"method": method,
				"docs": json.dumps(_slip_dict(LONG_START, LONG_END)),
			}
			self._assert_long_span_rejected(
				lambda method=method, payload=payload: self._call_method(
					"runserverobj", payload, EMPLOYEE_USER))

	def test_employee_user_permission_on_own_employee_still_rejects_span(self):
		self._user_permissions = {
			"Employee": [frappe._dict(doc=EMPLOYEE_ID, applicable_for=None, is_default=1)],
		}
		payload = {
			"method": "get_working_days_details",
			"docs": json.dumps(_slip_dict(LONG_START, LONG_END)),
		}
		self._assert_long_span_rejected(
			lambda: self._call_method("runserverobj", payload, EMPLOYEE_USER))

	def test_salary_slip_preview_rejects_multi_year_target_for_payroll_user(self):
		"""HR User can pass the create/read checks inside get_mapped_doc.

		for_preview is omitted, so the default leave path is used. ignore_permissions
		in the body must not widen who can run it; frappe.call drops that argument.
		"""
		self._user_permissions = frappe._dict()
		target = _slip_dict(LONG_START, LONG_END)
		payload = {
			"source_name": STRUCTURE,
			"target_doc": json.dumps(target),
			"employee": EMPLOYEE_ID,
			"ignore_permissions": 1,
		}
		self._assert_long_span_rejected(
			lambda: self._call_method(
				"erpnext.payroll.doctype.salary_structure.salary_structure.make_salary_slip",
				payload,
				HR_USER,
			))

	def test_employee_cannot_skip_preview_permission_checks(self):
		self._user_permissions = frappe._dict()
		target = _slip_dict(LONG_START, LONG_END)
		payload = {
			"source_name": STRUCTURE,
			"target_doc": json.dumps(target),
			"employee": EMPLOYEE_ID,
			"ignore_permissions": 1,
		}
		with self.assertRaises(frappe.PermissionError):
			self._call_method(
				"erpnext.payroll.doctype.salary_structure.salary_structure.make_salary_slip",
				payload,
				EMPLOYEE_USER,
			)
		self.assertEqual(self.db.leave_queries, 0)

	_user_permissions = frappe._dict()


if __name__ == "__main__":
	unittest.main()
