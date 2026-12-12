# -*- coding: utf-8 -*-
# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt
"""Unauthenticated Exotel webhooks must not write call logs or open popups.

These tests fail while a guest can post handle_incoming_call, handle_end_call,
or handle_missed_call and have ERPNext commit a Call Log or publish
show_call_popup / call_*_missed / call_*_ended. They pass once all three
methods reject the request unless Exotel Settings.webhook_verify_token is
non-empty and the request repeats that same value, and once a disabled
integration ignores every payload, including missed and ended calls.

A call log insert or realtime publish that happens before the request is
rejected still fails the test, even if a later rollback removes the row.

The guest dispatch below follows Frappe develop at ed69bc0c66ff3a43eb3fe77fc762c0a5d2c671e6
(the develop commit immediately before ERPNext c44d6b95464c6262cd3082441ea8432194dff8c4):
make_form_dict, validate_auth with no Authorization header, Guest session with no
csrf_token, allow_guest whitelist, then frappe.call. Select fields with no default
take their first option (Incoming), which is what makes the popup run.

Run from the repository root:

    python3 erpnext/erpnext_integrations/test_exotel_unauthenticated_webhook.py
"""

from __future__ import unicode_literals

import ast
import datetime
import importlib.util
import os
import re
import sys
import types
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
WEBHOOK_TOKEN = "placeholder-webhook-secret"
EMPLOYEE_USER = "agent@example.com"
OTHER_USER = "other@example.com"
EMPLOYEE_NUMBER = "919800011122"
DIALED_NUMBER = "+919800011122"
OTHER_NUMBER = "918888888888"
EXOPHONE = "08099990000"
CALLER = "+14155550100"
FORGED_RECORDING = "https://attacker.example/forged-recording.mp3"
ORIGINAL_RECORDING = "https://provider.example/original.mp3"
EMPLOYEE_GROUP = "Support Desk"

# frappe/contacts/doctype/contact/contact.py get_contact_with_phone_number
# at ed69bc0c66ff3a43eb3fe77fc762c0a5d2c671e6 lines 247-254.
GET_CONTACT_WITH_PHONE_NUMBER = '''
def get_contact_with_phone_number(number):
	if not number: return

	contacts = frappe.get_all('Contact Phone', filters=[
		['phone', 'like', '%{0}'.format(number)]
	], fields=["parent"], limit=1)

	return contacts[0].parent if contacts else None
'''

# frappe/core/doctype/dynamic_link/dynamic_link.py deduplicate_dynamic_links
# at ed69bc0c66ff3a43eb3fe77fc762c0a5d2c671e6 lines 15-27.
DEDUPLICATE_DYNAMIC_LINKS = '''
def deduplicate_dynamic_links(doc):
	links, duplicate = [], False
	for l in doc.links or []:
		t = (l.link_doctype, l.link_name)
		if not t in links:
			links.append(t)
		else:
			duplicate = True

	if duplicate:
		doc.links = []
		for l in links:
			doc.append('links', dict(link_doctype=l[0], link_name=l[1]))
'''

# frappe/utils/html_utils.py sanitize_html early return at
# ed69bc0c66ff3a43eb3fe77fc762c0a5d2c671e6 lines 49-63. Payloads with no tag
# are returned unchanged, which is the branch these call fields take.
def sanitize_html(html, linkify=False):
	if not isinstance(html, str):
		return html
	if "<" not in html and ">" not in html:
		return html
	raise AssertionError("this harness only implements the no-tag branch of sanitize_html")


def _exec_source(source, path, name, globs):
	module = ast.parse(source)
	for node in module.body:
		if isinstance(node, ast.FunctionDef) and node.name == name:
			segment = ast.get_source_segment(source, node)
			exec(compile(segment, path, "exec"), globs)
			return globs[name]
	raise RuntimeError("function {0} not found in {1}".format(name, path))


class _dict(dict):
	"""Attribute access matching frappe._dict at ed69bc0 lines 38-56."""

	def __getattr__(self, key):
		ret = self.get(key)
		if not ret and key.startswith("__"):
			raise AttributeError()
		return ret

	def __setattr__(self, key, value):
		self[key] = value

	def update(self, d):
		super(_dict, self).update(d)
		return self

	def copy(self):
		return _dict(dict(self).copy())


class ValidationError(Exception):
	pass


class PermissionError(Exception):
	pass


class CSRFTokenError(Exception):
	pass


class Flags(object):
	def __init__(self):
		self.ignore_permissions = False


class Cache(object):
	def __init__(self):
		self.store = {}

	def hget(self, key, field):
		return self.store.get(key, {}).get(field)

	def hset(self, key, field, value):
		self.store.setdefault(key, {})[field] = value


class MemoryDB(object):
	def __init__(self, world):
		self.world = world

	def commit(self):
		self.world.committed = self.world._copy_docs(self.world.docs)

	def rollback(self):
		self.world.docs = self.world._copy_docs(self.world.committed)

	def get_single_value(self, doctype, fieldname):
		row = self.world.docs.get((doctype, doctype))
		if not row:
			return None
		return row.get(fieldname)

	def get_value(self, doctype, name, fieldname):
		row = self.world.docs.get((doctype, name))
		if not row:
			return None
		if isinstance(fieldname, str):
			return row.get(fieldname)
		return [row.get(field) for field in fieldname]


class Document(object):
	"""Enough of frappe.model.document.Document to run CallLog hooks.

	insert/save follow document.py insert (check_permission via
	ignore_permissions, before_insert, validate, db insert, after_insert,
	on_update) and _save's update path (load_doc_before_save, validate,
	write, on_update). Naming uses field:id from naming.py set_name_from_naming_options.
	"""

	def __init__(self, data=None):
		data = data or {}
		self.flags = Flags()
		self._doc_before_save = None
		self.doctype = data.get("doctype")
		for key, value in data.items():
			setattr(self, key, value)

	def get(self, key, default=None):
		return getattr(self, key, default)

	def set(self, key, value):
		setattr(self, key, value)

	def is_new(self):
		return bool(getattr(self, "__islocal", False))

	def get_doc_before_save(self):
		return self._doc_before_save

	def append(self, field, value):
		rows = list(self.get(field) or [])
		row = _dict(value)
		rows.append(row)
		setattr(self, field, rows)
		return row

	def add_comment(self, *args, **kwargs):
		return None

	def save(self, *args, **kwargs):
		ignore_permissions = kwargs.get("ignore_permissions")
		if args:
			ignore_permissions = args[0]
		if ignore_permissions is not None:
			self.flags.ignore_permissions = ignore_permissions
		if self.is_new() or not self.get("name"):
			return self.insert()
		return self._update()

	def insert(self):
		if not self.flags.ignore_permissions:
			raise PermissionError(self.doctype)
		self._set_name_from_autoname()
		self.run_method("before_insert")
		self.run_method("validate")
		stored = _snapshot(self)
		WORLD.docs[(self.doctype, self.name)] = stored
		WORLD.mutations.append(("insert", self.doctype, self.name, dict(stored)))
		self.__islocal = 0
		self._doc_before_save = None
		self.run_method("after_insert")
		self.run_method("on_update")
		return self

	def _update(self):
		if not self.flags.ignore_permissions:
			raise PermissionError(self.doctype)
		previous = WORLD.docs.get((self.doctype, self.name))
		self._doc_before_save = Document(dict(previous)) if previous else None
		self.run_method("validate")
		stored = _snapshot(self)
		WORLD.docs[(self.doctype, self.name)] = stored
		WORLD.mutations.append(("update", self.doctype, self.name, dict(stored)))
		self.run_method("on_update")
		return self

	def _set_name_from_autoname(self):
		# naming.py set_name_from_naming_options / _field_autoname / validate_name.
		# Call Log autoname is "field:id" (call_log.json).
		if self.doctype == "Exotel Settings":
			self.name = self.doctype
			return
		meta = _call_log_meta()
		autoname = meta.get("autoname") or ""
		if autoname.startswith("field:"):
			fieldname = autoname[6:]
			name = ("" if self.get(fieldname) is None else str(self.get(fieldname))).strip()
		else:
			name = self.get("name")
		if not name:
			frappe.throw("No Name Specified for {0}".format(self.doctype))
		if "<" in name or ">" in name:
			frappe.throw("Name cannot contain special characters like '<' '>'")
		self.name = name.strip()

	def run_method(self, method, *args, **kwargs):
		fn = getattr(self, method, None)
		if callable(fn):
			return fn(*args, **kwargs)


def _snapshot(doc):
	data = {"doctype": doc.doctype, "name": doc.get("name")}
	for key, value in vars(doc).items():
		if key.startswith("_") or key == "flags":
			continue
		if key == "links" and isinstance(value, list):
			data[key] = [_dict(row) for row in value]
		else:
			data[key] = value
	return data


def _call_log_meta():
	import json
	path = os.path.join(
		REPO_ROOT, "erpnext", "telephony", "doctype", "call_log", "call_log.json"
	)
	with open(path, "r") as handle:
		return json.load(handle)


def _apply_select_defaults(data, meta):
	"""create_new.py get_static_default_value lines 110-111.

	A Select with no explicit default uses its first option. Call Log type
	therefore becomes Incoming on frappe.new_doc.
	"""
	for df in meta.get("fields", []):
		fieldname = df.get("fieldname")
		if df.get("fieldtype") == "Table":
			data.setdefault(fieldname, [])
			continue
		if data.get(fieldname) not in (None, ""):
			continue
		if df.get("default"):
			data[fieldname] = df.get("default")
		elif (
			df.get("fieldtype") == "Select"
			and df.get("options")
			and df.get("options") not in ("[Select]", "Loading...")
		):
			data[fieldname] = df.get("options").split("\n")[0]


def _sql_like(value, pattern):
	if value is None:
		return False
	regex = []
	index = 0
	text = str(pattern)
	while index < len(text):
		char = text[index]
		if char == "\\" and index + 1 < len(text):
			regex.append(re.escape(text[index + 1]))
			index += 2
			continue
		if char == "%":
			regex.append(".*")
		elif char == "_":
			regex.append(".")
		else:
			regex.append(re.escape(char))
		index += 1
	return re.match("".join(regex) + r"\Z", str(value), re.IGNORECASE) is not None


def _conditions(filters):
	conditions = []
	if not filters:
		return conditions
	if isinstance(filters, dict):
		items = filters.items()
		for field, expected in items:
			if isinstance(expected, (list, tuple)) and expected and isinstance(expected[0], str):
				conditions.append((field, expected[0], expected[1] if len(expected) > 1 else None))
			else:
				conditions.append((field, "=", expected))
		return conditions
	for item in filters:
		if len(item) == 4:
			conditions.append((item[1], item[2], item[3]))
		elif len(item) == 3:
			conditions.append((item[0], item[1], item[2]))
		else:
			conditions.append((item[0], "=", item[1]))
	return conditions


def _match_one(row, field, operator, expected):
	actual = row.get(field)
	if operator in ("=", "=="):
		return actual == expected
	if operator == "!=":
		return actual != expected
	if operator == "like":
		return _sql_like(actual, expected)
	if operator == "<=":
		return actual is not None and actual <= expected
	if operator == ">=":
		return actual is not None and actual >= expected
	if operator == "in":
		return actual in (expected or ())
	raise AssertionError("filter operator not used by this path: {0}".format(operator))


def _row_matches(row, filters, or_filters):
	if not all(_match_one(row, *cond) for cond in _conditions(filters)):
		return False
	or_conditions = _conditions(or_filters)
	if not or_conditions:
		return True
	return any(_match_one(row, *cond) for cond in or_conditions)


class World(object):
	def __init__(self):
		self.docs = {}
		self.committed = {}
		self.mutations = []
		self.realtime_events = []
		self.cache = Cache()
		self.db = MemoryDB(self)

	def reset(self):
		self.docs = {}
		self.committed = {}
		self.mutations = []
		self.realtime_events = []
		self.cache = Cache()
		self.db = MemoryDB(self)
		frappe.cache = lambda: self.cache
		frappe.db = self.db

	def begin_request(self):
		self.mutations = []
		self.realtime_events = []

	def _copy_docs(self, docs):
		copied = {}
		for key, row in docs.items():
			copied[key] = dict(row)
			if isinstance(row.get("links"), list):
				copied[key]["links"] = [dict(link) for link in row["links"]]
		return copied

	def put(self, doctype, name, fields):
		row = dict(fields)
		row["doctype"] = doctype
		row["name"] = name
		self.docs[(doctype, name)] = row

	def commit_setup(self):
		self.committed = self._copy_docs(self.docs)
		self.mutations = []
		self.realtime_events = []

	def call_logs(self):
		rows = []
		for (doctype, name), row in sorted(self.docs.items(), key=lambda item: item[0][1]):
			if doctype == "Call Log":
				rows.append(dict(row))
		return rows


WORLD = World()


def _install_frappe():
	frappe_mod = types.ModuleType("frappe")
	frappe_mod._dict = _dict
	frappe_mod.whitelist = _whitelist
	frappe_mod.whitelisted = []
	frappe_mod.guest_methods = []
	frappe_mod.xss_safe_methods = []
	frappe_mod.allowed_http_methods_for_whitelisted_func = {}
	frappe_mod.ValidationError = ValidationError
	frappe_mod.PermissionError = PermissionError
	frappe_mod.CSRFTokenError = CSRFTokenError
	frappe_mod.throw = _throw
	frappe_mod._ = lambda msg, *args, **kwargs: msg
	frappe_mod.conf = _dict()
	frappe_mod.flags = _dict()
	frappe_mod.local = types.SimpleNamespace(flags=_dict(), form_dict=_dict(), session=None, request=None)
	frappe_mod.session = _dict(user="Guest", data=_dict(user="Guest"))
	frappe_mod.cache = lambda: WORLD.cache
	frappe_mod.db = WORLD.db
	frappe_mod.get_all = _get_all
	frappe_mod.get_doc = _get_doc
	frappe_mod.new_doc = _new_doc
	frappe_mod.get_single = lambda doctype: _get_doc(doctype, doctype)
	frappe_mod.publish_realtime = _publish_realtime
	frappe_mod.log_error = lambda *args, **kwargs: None
	frappe_mod.get_request_header = lambda key, default=None: {} if False else _request_header(key, default)

	utils_mod = types.ModuleType("frappe.utils")
	utils_mod.sanitize_html = sanitize_html
	utils_mod.nowtime = _nowtime
	utils_mod.get_weekday = _get_weekday
	frappe_mod.utils = utils_mod

	model_mod = types.ModuleType("frappe.model")
	document_mod = types.ModuleType("frappe.model.document")
	document_mod.Document = Document
	model_mod.document = document_mod

	sys.modules["frappe"] = frappe_mod
	sys.modules["frappe.utils"] = utils_mod
	sys.modules["frappe.model"] = model_mod
	sys.modules["frappe.model.document"] = document_mod
	return frappe_mod


def _whitelist(allow_guest=False, xss_safe=False, methods=None):
	# frappe/__init__.py whitelist at ed69bc0 lines 531-563.
	if not methods:
		methods = ["GET", "POST", "PUT", "DELETE"]

	def innerfn(fn):
		frappe.whitelisted.append(fn)
		frappe.allowed_http_methods_for_whitelisted_func[fn] = methods
		if allow_guest:
			frappe.guest_methods.append(fn)
			if xss_safe:
				frappe.xss_safe_methods.append(fn)
		return fn

	return innerfn


def _throw(msg, exc=ValidationError, **kwargs):
	raise exc(msg)


def _request_header(key, default=None):
	headers = getattr(frappe.local.request, "headers", {}) or {}
	return headers.get(key, default)


def _nowtime():
	# frappe/utils/data.py nowtime at ed69bc0 lines 197-199. TIME_FORMAT is %H:%M:%S.%f.
	return datetime.datetime.now().strftime("%H:%M:%S.%f")


def _get_weekday(when=None):
	# frappe/utils/data.py get_weekday / get_weekdays at ed69bc0 lines 454-461.
	if not when:
		when = datetime.datetime.now()
	weekdays = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
	return weekdays[when.weekday()]


def _publish_realtime(event=None, message=None, room=None, user=None, doctype=None, docname=None, task_id=None, after_commit=False):
	# frappe/realtime.py publish_realtime emits immediately when after_commit is false
	# (ed69bc0 lines 99-104 and 106-114). A later db.rollback does not unsend it.
	info = {}
	if hasattr(message, "get"):
		info = {
			key: message.get(key)
			for key in ("name", "id", "from", "to", "status", "recording_url", "medium", "type")
		}
	if user and not room:
		room = "user:" + user
	WORLD.realtime_events.append({
		"event": event,
		"user": user,
		"room": room,
		"message": info,
	})


def _get_all(doctype, *args, **kwargs):
	# frappe/__init__.py get_all ignores permissions (ed69bc0 lines 1375-1400) and
	# DatabaseQuery.execute swaps a dict in the fields position into filters
	# (db_query.py lines 51-55) and honors limit (line 72).
	fields = kwargs.get("fields")
	filters = kwargs.get("filters")
	if args:
		first = args[0]
		if isinstance(first, dict) or (isinstance(first, list) and first and isinstance(first[0], (list, tuple))):
			filters = first
		elif isinstance(first, list):
			fields = first
	or_filters = kwargs.get("or_filters")
	limit = kwargs.get("limit")
	if limit is None:
		limit = kwargs.get("limit_page_length")
	if not limit:
		limit = None
	rows = [row for (stored_doctype, _name), row in WORLD.docs.items() if stored_doctype == doctype]
	rows = [row for row in rows if _row_matches(row, filters, or_filters)]
	order_by = kwargs.get("order_by") or ""
	if "creation" in order_by and "desc" in order_by.lower():
		rows = list(reversed(rows))
	if limit:
		rows = rows[: int(limit)]
	projected = []
	for row in rows:
		if not fields:
			item = _dict(name=row.get("name"))
		else:
			item = _dict((field, row.get(field)) for field in fields)
		projected.append(item)
	return projected


def _get_doc(*args, **kwargs):
	if len(args) == 1 and isinstance(args[0], dict):
		data = dict(args[0])
	elif len(args) >= 2:
		stored = WORLD.docs.get((args[0], args[1]))
		if stored is None:
			raise frappe.PermissionError("missing {0} {1}".format(args[0], args[1]))
		data = dict(stored)
		data["__islocal"] = 0
	else:
		raise AssertionError("unsupported get_doc arguments")
	cls = CallLog if data.get("doctype") == "Call Log" else Document
	return cls(data)


def _new_doc(doctype):
	data = {
		"doctype": doctype,
		"__islocal": 1,
		"owner": frappe.session.user,
		"docstatus": 0,
	}
	if doctype == "Call Log":
		_apply_select_defaults(data, _call_log_meta())
	return _get_doc(data)


def _register_package(name, path):
	module = types.ModuleType(name)
	module.__path__ = [path]
	module.__package__ = name
	sys.modules[name] = module
	return module


def _load_module(name, path):
	spec = importlib.util.spec_from_file_location(name, path)
	module = importlib.util.module_from_spec(spec)
	sys.modules[name] = module
	spec.loader.exec_module(module)
	return module


def _install_product_modules():
	requests_mod = types.ModuleType("requests")
	sys.modules["requests"] = requests_mod

	globs = {"frappe": frappe}
	contact_fn = _exec_source(GET_CONTACT_WITH_PHONE_NUMBER, "contact.py", "get_contact_with_phone_number", globs)
	dedupe_fn = _exec_source(DEDUPLICATE_DYNAMIC_LINKS, "dynamic_link.py", "deduplicate_dynamic_links", globs)
	lead_path = os.path.join(REPO_ROOT, "erpnext", "crm", "doctype", "lead", "lead.py")
	with open(lead_path, "r") as handle:
		lead_source = handle.read()
	lead_fn = _exec_source(lead_source, lead_path, "get_lead_with_phone_number", globs)

	for module_name in (
		"frappe.contacts",
		"frappe.contacts.doctype",
		"frappe.contacts.doctype.contact",
		"frappe.core",
		"frappe.core.doctype",
		"frappe.core.doctype.dynamic_link",
	):
		_register_package(module_name, module_name.replace(".", "/"))
	contact_mod = types.ModuleType("frappe.contacts.doctype.contact.contact")
	contact_mod.get_contact_with_phone_number = contact_fn
	sys.modules["frappe.contacts.doctype.contact.contact"] = contact_mod
	link_mod = types.ModuleType("frappe.core.doctype.dynamic_link.dynamic_link")
	link_mod.deduplicate_dynamic_links = dedupe_fn
	sys.modules["frappe.core.doctype.dynamic_link.dynamic_link"] = link_mod

	_register_package("erpnext", os.path.join(REPO_ROOT, "erpnext"))
	_register_package("erpnext.crm", os.path.join(REPO_ROOT, "erpnext", "crm"))
	_register_package("erpnext.crm.doctype", os.path.join(REPO_ROOT, "erpnext", "crm", "doctype"))
	_register_package("erpnext.crm.doctype.lead", os.path.join(REPO_ROOT, "erpnext", "crm", "doctype", "lead"))
	lead_mod = types.ModuleType("erpnext.crm.doctype.lead.lead")
	lead_mod.get_lead_with_phone_number = lead_fn
	sys.modules["erpnext.crm.doctype.lead.lead"] = lead_mod

	utils = _load_module(
		"erpnext.crm.doctype.utils",
		os.path.join(REPO_ROOT, "erpnext", "crm", "doctype", "utils.py"),
	)
	sys.modules["erpnext.crm.doctype.utils"] = utils

	_register_package("erpnext.telephony", os.path.join(REPO_ROOT, "erpnext", "telephony"))
	_register_package("erpnext.telephony.doctype", os.path.join(REPO_ROOT, "erpnext", "telephony", "doctype"))
	_register_package(
		"erpnext.telephony.doctype.call_log",
		os.path.join(REPO_ROOT, "erpnext", "telephony", "doctype", "call_log"),
	)
	call_log = _load_module(
		"erpnext.telephony.doctype.call_log.call_log",
		os.path.join(REPO_ROOT, "erpnext", "telephony", "doctype", "call_log", "call_log.py"),
	)

	_register_package(
		"erpnext.erpnext_integrations",
		os.path.join(REPO_ROOT, "erpnext", "erpnext_integrations"),
	)
	exotel = _load_module(
		"erpnext.erpnext_integrations.exotel_integration",
		os.path.join(REPO_ROOT, "erpnext", "erpnext_integrations", "exotel_integration.py"),
	)
	return call_log, exotel


frappe = _install_frappe()
CallLogModule, exotel = _install_product_modules()
CallLog = CallLogModule.CallLog


def _validate_auth():
	# frappe/api.py validate_auth at ed69bc0 lines 151-153.
	# No Authorization header means the session user is left as Guest.
	if frappe.get_request_header("Authorization") is None:
		return
	raise AssertionError("this harness does not send an Authorization header")


def _validate_csrf_token():
	# frappe/auth.py HTTPRequest.validate_csrf_token at ed69bc0 lines 67-74.
	# A Guest session started without a csrf_token skips the check.
	request = frappe.local.request
	if request and request.method in ("POST", "PUT", "DELETE"):
		if not frappe.local.session:
			return
		if (
			not frappe.local.session.data.csrf_token
			or frappe.local.session.data.device == "mobile"
			or frappe.conf.get("ignore_csrf", None)
		):
			return
		frappe.throw("Invalid Request", frappe.CSRFTokenError)


def _is_whitelisted(method):
	# frappe/handler.py is_whitelisted at ed69bc0 lines 78-92.
	if frappe.session["user"] == "Guest":
		if method not in frappe.guest_methods:
			frappe.throw("Not permitted", frappe.PermissionError)
		if method not in frappe.xss_safe_methods:
			for key, value in list(frappe.form_dict.items()):
				if isinstance(value, str):
					frappe.form_dict[key] = frappe.utils.sanitize_html(value)
	elif method not in frappe.whitelisted:
		frappe.throw("Not permitted", frappe.PermissionError)


def guest_post(method_name, payload):
	"""POST /api/method/<method> with no cookies and no Authorization header."""
	WORLD.begin_request()
	form = _dict(payload)
	form["cmd"] = method_name
	frappe.local.form_dict = form
	frappe.form_dict = form
	request = types.SimpleNamespace(
		method="POST",
		form=form,
		args=form,
		cookies={},
		headers={},
		path="/api/method/" + method_name,
		content_type="application/x-www-form-urlencoded",
	)
	frappe.local.request = request
	frappe.request = request
	# LoginManager leaves the user as Guest when sid is missing (auth.py 112-121
	# and sessions.py 198-199, 279-280). Guest session data has no csrf_token.
	session = _dict(user="Guest", data=_dict({"user": "Guest"}))
	frappe.local.session = session
	frappe.session = session

	_validate_auth()
	_validate_csrf_token()

	# frappe/api.py lines 56-58: /api/method/<method> sets cmd and calls handler.handle,
	# which calls execute_cmd (handler.py 43-70).
	if frappe.conf.get("rate_limit"):
		raise AssertionError("rate_limit is not configured on a default site")
	method = {
		"erpnext.erpnext_integrations.exotel_integration.handle_incoming_call": exotel.handle_incoming_call,
		"erpnext.erpnext_integrations.exotel_integration.handle_end_call": exotel.handle_end_call,
		"erpnext.erpnext_integrations.exotel_integration.handle_missed_call": exotel.handle_missed_call,
	}[method_name]
	_is_whitelisted(method)
	if request.method not in frappe.allowed_http_methods_for_whitelisted_func[method]:
		frappe.throw("Not permitted", frappe.PermissionError)
	# frappe/__init__.py call/get_newargs at ed69bc0 lines 1129-1156.
	newargs = _dict(form)
	newargs.pop("ignore_permissions", None)
	newargs.pop("flags", None)
	return method(**newargs)


INCOMING = "erpnext.erpnext_integrations.exotel_integration.handle_incoming_call"
END_CALL = "erpnext.erpnext_integrations.exotel_integration.handle_end_call"
MISSED_CALL = "erpnext.erpnext_integrations.exotel_integration.handle_missed_call"


class TestExotelUnauthenticatedWebhook(unittest.TestCase):
	def setUp(self):
		WORLD.reset()
		frappe.conf = _dict()
		self._seed_desk()
		self._set_exotel(enabled=1, token=WEBHOOK_TOKEN)

	def _seed_desk(self):
		WORLD.put("Employee", "EMP-scheduled", {
			"cell_number": EMPLOYEE_NUMBER,
			"user_id": EMPLOYEE_USER,
		})
		WORLD.put("Employee", "EMP-other", {
			"cell_number": OTHER_NUMBER,
			"user_id": OTHER_USER,
		})
		WORLD.put("Employee Group Table", "EG-1", {
			"parent": EMPLOYEE_GROUP,
			"user_id": EMPLOYEE_USER,
		})
		WORLD.put("Communication Medium Timeslot", "SLOT-1", {
			"parent": EXOPHONE,
			"day_of_week": _get_weekday(),
			"from_time": "00:00:00.000000",
			"to_time": "23:59:59.999999",
			"employee_group": EMPLOYEE_GROUP,
		})

	def _set_exotel(self, enabled, token):
		WORLD.put("Exotel Settings", "Exotel Settings", {
			"enabled": enabled,
			"webhook_verify_token": token,
			"account_sid": "placeholder-account-sid",
			"api_key": "placeholder-api-key",
			"api_token": "placeholder-api-token",
		})
		WORLD.commit_setup()

	def _seed_call_log(self, call_sid, to_number="15550001111"):
		WORLD.put("Call Log", call_sid, {
			"id": call_sid,
			"from": CALLER,
			"to": to_number,
			"medium": EXOPHONE,
			"status": "Ringing",
			"type": "Incoming",
			"recording_url": ORIGINAL_RECORDING,
			"duration": 0,
			"links": [],
		})
		WORLD.commit_setup()

	def _payload(self, call_sid, **extra):
		payload = {
			"CallSid": call_sid,
			"CallFrom": CALLER,
			"DialWhomNumber": DIALED_NUMBER,
			"To": EXOPHONE,
			"Status": "ringing",
			"RecordingUrl": FORGED_RECORDING,
			"DialCallDuration": "12",
		}
		payload.update(extra)
		return payload

	def _reject(self, method_name, payload):
		baseline_logs = WORLD.call_logs()
		try:
			guest_post(method_name, payload)
		except Exception:
			pass
		call_mutations = [row for row in WORLD.mutations if row[1] == "Call Log"]
		self.assertEqual(
			[call_mutations, WORLD.realtime_events, WORLD.call_logs()],
			[[], [], baseline_logs],
			"webhook wrote a Call Log or published a realtime event: mutations={0} events={1}".format(
				call_mutations, WORLD.realtime_events
			),
		)

	def test_guest_methods_are_the_webhook_entry_points(self):
		for method in (exotel.handle_incoming_call, exotel.handle_end_call, exotel.handle_missed_call):
			self.assertIn(method, frappe.guest_methods)
			self.assertIn("POST", frappe.allowed_http_methods_for_whitelisted_func[method])

	def test_guest_incoming_without_secret_does_not_create_log_or_popup(self):
		self._reject(INCOMING, self._payload("CA-forged-0001"))

	def test_guest_incoming_with_wrong_secret_does_not_create_log_or_popup(self):
		self._reject(INCOMING, self._payload("CA-forged-0002", webhook_verify_token=WEBHOOK_TOKEN + "-wrong"))

	def test_empty_webhook_secret_rejects_incoming_call(self):
		self._set_exotel(enabled=1, token="")
		self._reject(INCOMING, self._payload("CA-forged-0003", webhook_verify_token=""))
		self._reject(INCOMING, self._payload("CA-forged-0004"))

	def test_guest_incoming_does_not_update_existing_log_without_secret(self):
		self._seed_call_log("CA-existing-incoming")
		self._reject(INCOMING, self._payload("CA-existing-incoming"))

	def test_guest_missed_call_does_not_update_without_secret(self):
		self._seed_call_log("CA-existing-missed")
		self._reject(MISSED_CALL, self._payload("CA-existing-missed"))

	def test_guest_end_call_does_not_update_without_secret(self):
		self._seed_call_log("CA-existing-ended")
		self._reject(END_CALL, self._payload("CA-existing-ended", DialCallStatus="completed"))

	def test_disabled_integration_ignores_incoming_and_missed(self):
		self._set_exotel(enabled=0, token=WEBHOOK_TOKEN)
		self._seed_call_log("CA-disabled-missed")
		authed = {"webhook_verify_token": WEBHOOK_TOKEN}
		self._reject(INCOMING, self._payload("CA-disabled-new", **authed))
		self._reject(MISSED_CALL, self._payload("CA-disabled-missed", **authed))

	def test_disabled_integration_ignores_end_call(self):
		self._set_exotel(enabled=0, token=WEBHOOK_TOKEN)
		self._seed_call_log("CA-disabled-ended")
		self._reject(END_CALL, self._payload("CA-disabled-ended", webhook_verify_token=WEBHOOK_TOKEN))

	def test_matching_secret_creates_readable_log_and_popup_when_enabled(self):
		import json
		guest_post(INCOMING, self._payload("CA-legit-0001", webhook_verify_token=WEBHOOK_TOKEN))
		logs = WORLD.call_logs()
		self.assertEqual(len(logs), 1)
		log = logs[0]
		self.assertEqual(log.get("id"), "CA-legit-0001")
		self.assertEqual(log.get("type"), "Incoming")
		self.assertEqual(log.get("status"), "Ringing")
		self.assertEqual(log.get("to"), DIALED_NUMBER)
		self.assertEqual(log.get("from"), CALLER)
		# create_call_log does not copy RecordingUrl; the update handlers do.
		self.assertFalse(log.get("recording_url"))
		popups = [event for event in WORLD.realtime_events if event["event"] == "show_call_popup"]
		self.assertEqual([event["user"] for event in popups], [EMPLOYEE_USER])

		guest_post(INCOMING, self._payload("CA-legit-0001", webhook_verify_token=WEBHOOK_TOKEN))
		updated = WORLD.docs[("Call Log", "CA-legit-0001")]
		self.assertEqual(updated.get("recording_url"), FORGED_RECORDING)

		permission_path = os.path.join(
			REPO_ROOT, "erpnext", "telephony", "doctype", "call_log", "call_log.json"
		)
		with open(permission_path, "r") as handle:
			meta = json.load(handle)
		employee_perm = [row for row in meta["permissions"] if row.get("role") == "Employee"]
		self.assertEqual(employee_perm[0].get("read"), 1)

	def test_matching_secret_updates_missed_and_ended_when_enabled(self):
		self._seed_call_log("CA-legit-missed")
		guest_post(MISSED_CALL, self._payload("CA-legit-missed", webhook_verify_token=WEBHOOK_TOKEN))
		log = WORLD.docs[("Call Log", "CA-legit-missed")]
		self.assertEqual(log.get("status"), "Missed")
		self.assertEqual(log.get("recording_url"), FORGED_RECORDING)
		self.assertTrue(any(event["event"] == "show_call_popup" for event in WORLD.realtime_events))

		self._seed_call_log("CA-legit-ended")
		guest_post(END_CALL, self._payload("CA-legit-ended", webhook_verify_token=WEBHOOK_TOKEN))
		ended = WORLD.docs[("Call Log", "CA-legit-ended")]
		self.assertEqual(ended.get("status"), "Completed")
		self.assertEqual(ended.get("recording_url"), FORGED_RECORDING)
		self.assertTrue(any(
			event["event"] == "call_CA-legit-ended_ended" for event in WORLD.realtime_events
		))


if __name__ == "__main__":
	unittest.main()
