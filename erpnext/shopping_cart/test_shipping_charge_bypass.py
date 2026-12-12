# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Shopping-cart shipping charge bypass.

A signed-in cart customer can pass any Shipping Rule name to
erpnext.shopping_cart.cart.apply_shipping_rule. The allowed-rule query runs
only when the quotation has no rule yet, so a disabled rule or a rule with no
country is stored and copied onto the Sales Order.

These tests fail while that behavior is present and pass once a disallowed
name is rejected before it is applied or saved. They execute the product
functions (cart, ShippingRule.apply, taxes, and the v13 document mapper).

Run:
  python3 erpnext/shopping_cart/test_shipping_charge_bypass.py
"""

from __future__ import unicode_literals

import importlib.util
import json
import math
import os
import sys
import types
import unittest


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
	sys.path.insert(0, REPO_ROOT)

USER = "cart-customer@example.com"
CUSTOMER = "CART-CUSTOMER"
ADDRESS = "ADDR-GERMANY"
ALLOWED_RULE = "Standard Shipping"
ALLOWED_AMOUNT = 25.0
DISABLED_RULE = "Disabled Free Shipping"
UNRESTRICTED_RULE = "Unrestricted Free Shipping"
OTHER_COUNTRY_RULE = "France Only Shipping"
ATTACK_AMOUNT = 0.0
ITEM = "WEB-ITEM"


def cint(s):
	"""frappe.utils.data.cint at frappe 1d628d0a13."""
	try:
		num = int(float(s))
	except Exception:
		num = 0
	return num


def rounded(num, precision=0):
	"""frappe.utils.data.rounded at frappe 1d628d0a13."""
	precision = cint(precision)
	multiplier = 10 ** precision
	num = round(num * multiplier if precision else num, 8)
	floor_num = math.floor(num)
	decimal_part = num - floor_num
	if not precision and decimal_part == 0.5:
		num = floor_num if (floor_num % 2 == 0) else floor_num + 1
	else:
		if decimal_part == 0.5:
			num = floor_num + 1
		else:
			num = round(num)
	return (num / multiplier) if precision else num


def flt(s, precision=None):
	"""frappe.utils.data.flt at frappe 1d628d0a13."""
	if isinstance(s, str):
		s = s.replace(",", "")
	try:
		num = float(s)
		if precision is not None:
			num = rounded(num, precision)
	except Exception:
		num = 0.0
	return num


def cstr(value):
	if value is None:
		return ""
	return str(value)


class ValidationError(Exception):
	pass


class PermissionError(Exception):
	pass


class DoesNotExistError(Exception):
	pass


class _dict(dict):
	def __getattr__(self, key):
		# frappe._dict returns None for a missing key.
		return self.get(key)

	def __setattr__(self, key, value):
		self[key] = value


def compare(left, operator, right):
	if operator == "=":
		return left == right
	if operator == "!=":
		return left != right
	if operator == "in":
		return left in (right or [])
	if operator == "not in":
		return left not in (right or [])
	if operator == "^":
		import re
		return bool(re.search(right or "", cstr(left)))
	return False


def _filter(data, filters, limit=None):
	"""frappe.model.base_document._filter equality / in / regex subset."""
	out = []
	if not data:
		return out
	normalized = {}
	for field, value in (filters or {}).items():
		if not isinstance(value, (tuple, list)):
			if isinstance(value, str) and value.startswith("^"):
				value = ("^", value[1:])
			else:
				value = ("=", value)
		normalized[field] = value
	for row in data:
		keep = True
		for field, (operator, expected) in normalized.items():
			current = row.get(field) if hasattr(row, "get") else getattr(row, field, None)
			if not compare(current, operator, expected):
				keep = False
				break
		if keep:
			out.append(row)
			if limit and len(out) >= limit:
				break
	return out


class Flags(object):
	def __init__(self):
		self.ignore_permissions = False


class Field(object):
	def __init__(self, spec):
		self.fieldname = spec.get("fieldname")
		self.fieldtype = spec.get("fieldtype")
		self.options = spec.get("options")
		self.no_copy = spec.get("no_copy") or 0
		self.fetch_from = spec.get("fetch_from")
		self.read_only = spec.get("read_only") or 0
		self.label = spec.get("label")

	def get(self, key, default=None):
		return getattr(self, key, default)


class Meta(object):
	def __init__(self, doctype, fields):
		self.name = doctype
		self.fields = fields

	def get_field(self, fieldname):
		for field in self.fields:
			if field.fieldname == fieldname:
				return field
		return None

	def get(self, key, filters=None):
		if key != "fields":
			return []
		if not filters:
			return list(self.fields)
		return _filter(self.fields, filters)

	def get_table_fields(self):
		return [field for field in self.fields if field.fieldtype in ("Table", "Table MultiSelect")]


def load_meta(doctype, path):
	with open(path, "r") as handle:
		spec = json.load(handle)
	return Meta(doctype, [Field(field) for field in spec.get("fields", [])])


METAS = {}


def meta_for(doctype):
	if doctype not in METAS:
		METAS[doctype] = Meta(doctype, [])
	return METAS[doctype]


class Doc(object):
	def __init__(self, doctype=None, data=None):
		object.__setattr__(self, "_values", {})
		object.__setattr__(self, "flags", Flags())
		object.__setattr__(self, "meta", meta_for(doctype) if doctype else Meta(None, []))
		self.doctype = doctype
		self.docstatus = 0
		for field in self.meta.get_table_fields():
			self._values[field.fieldname] = []
		if data:
			self.update(data)
		if doctype and not self.doctype:
			self.doctype = doctype

	def __setattr__(self, name, value):
		if name in ("_values", "flags", "meta") or name.startswith("_"):
			object.__setattr__(self, name, value)
		else:
			self._values[name] = value

	def __getattr__(self, name):
		if name.startswith("_"):
			raise AttributeError(name)
		return self._values.get(name)

	def get(self, key=None, filters=None, limit=None, default=None):
		if key is None:
			return dict(self._values)
		if filters is not None and not isinstance(filters, dict):
			default = filters
			filters = None
		if key in self._values:
			value = self._values[key]
		else:
			value = default
		if isinstance(value, list) and isinstance(filters, dict):
			return _filter(value, filters, limit)
		return value

	def set(self, key, value, as_value=False):
		if isinstance(value, list) and not as_value:
			self._values[key] = []
			for row in value:
				self.append(key, row)
		else:
			self._values[key] = value

	def append(self, key, value=None):
		if value is None:
			value = {}
		rows = self._values.setdefault(key, [])
		if isinstance(value, Doc):
			child = value
		elif isinstance(value, dict):
			field = self.meta.get_field(key)
			child_doctype = value.get("doctype") or (field.options if field else None)
			child = Doc(child_doctype, value)
		else:
			raise ValueError("cannot append %r" % (value,))
		child.parentfield = key
		child.parenttype = self.doctype
		child.parent_doc = self
		rows.append(child)
		child.idx = len(rows)
		return child

	def update(self, data):
		if not data:
			return self
		items = data.items() if isinstance(data, dict) else data.__dict__.items()
		for key, value in items:
			if isinstance(value, list):
				self.set(key, value)
			else:
				self.set(key, value, as_value=True)
		return self

	def as_dict(self):
		out = {"doctype": self.doctype, "name": self.get("name")}
		for key, value in self._values.items():
			if isinstance(value, list):
				out[key] = [row.as_dict() if isinstance(row, Doc) else row for row in value]
			else:
				out[key] = value
		return out

	def precision(self, fieldname, parentfield=None):
		return 2

	def round_floats_in(self, doc, fieldnames=None):
		if not fieldnames:
			fieldnames = [field.fieldname for field in doc.meta.get(
				"fields", {"fieldtype": ["in", ["Currency", "Float", "Percent"]]})]
		for fieldname in fieldnames:
			doc.set(fieldname, flt(doc.get(fieldname), self.precision(fieldname, doc.get("parentfield"))), as_value=True)

	def set_missing_values(self, for_validate=False):
		return None

	def is_rounded_total_disabled(self):
		# accounts_controller.py:977-981. No Global Defaults row in this fixture,
		# so the single value is empty and rounding stays enabled.
		if self.meta.get_field("disable_rounded_total"):
			return self.disable_rounded_total
		try:
			return sys.modules["frappe"].db.get_single_value("Global Defaults", "disable_rounded_total")
		except DoesNotExistError:
			return None

	def calculate_commission(self):
		return None

	def calculate_contribution(self):
		return None

	def set_price_list_and_item_details(self, for_validate=False):
		# cart.set_price_list_and_rate clears item rates before this runs.
		# Restoring the fixture price lets the real tax calculator run. Fixed
		# shipping amounts do not come from the item rate.
		for item in self.get("items") or []:
			if not item.qty:
				item.qty = 1
			if not item.rate:
				item.rate = 10
			if not item.price_list_rate:
				item.price_list_rate = item.rate
			if item.discount_percentage is None:
				item.discount_percentage = 0
			if item.discount_amount is None:
				item.discount_amount = 0

	def append_taxes_from_master(self, tax_master_doctype=None):
		return None

	def set_onload(self, key, value):
		current = self.get("_onload") or {}
		current[key] = value
		self.set("_onload", current, as_value=True)

	def get_parentfield_of_doctype(self, doctype):
		# frappe.model.base_document.BaseDocument.get_parentfield_of_doctype
		fieldname = [df.fieldname for df in self.meta.get_table_fields() if df.options == doctype]
		return fieldname[0] if fieldname else None

	def run_method(self, method, *args, **kwargs):
		fn = getattr(self, method, None)
		if callable(fn):
			return fn(*args, **kwargs)
		return None

	def save(self, *args, **kwargs):
		if kwargs.get("ignore_permissions"):
			self.flags.ignore_permissions = True
		if not self.flags.ignore_permissions:
			raise PermissionError("Customer cannot write %s" % self.doctype)
		self.name = self.name or self._assign_name()
		self.calculate_taxes_and_totals()
		remember(self)
		return self

	def insert(self, ignore_permissions=None, **kwargs):
		if ignore_permissions:
			self.flags.ignore_permissions = True
		if not self.flags.ignore_permissions:
			raise PermissionError("Customer cannot insert %s" % self.doctype)
		self.name = self.name or self._assign_name()
		self.calculate_taxes_and_totals()
		remember(self)
		return self

	def submit(self):
		if not self.flags.ignore_permissions:
			raise PermissionError("Customer cannot submit %s" % self.doctype)
		self.docstatus = 1
		self.calculate_taxes_and_totals()
		remember(self)
		return self

	def _assign_name(self):
		return "%s-%s" % (self.doctype or "DOC", len(STORE) + 1)

	def calculate_taxes_and_totals(self):
		# accounts_controller.calculate_taxes_and_totals: run the tax class,
		# then commission. Commission does not change an Actual shipping row.
		if TAXES is None:
			return
		TAXES.calculate_taxes_and_totals(self)
		if self.doctype in ("Quotation", "Sales Order", "Delivery Note", "Sales Invoice"):
			self.calculate_commission()
			self.calculate_contribution()


STORE = []
SINGLES = {}
TAXES = None
SHIPPING_RULE_CLASS = None


def snapshot_values(doc):
	data = {"doctype": doc.doctype}
	for key, value in doc._values.items():
		if key == "parent_doc" or callable(value):
			continue
		if isinstance(value, list):
			copied = []
			for row in value:
				copied.append(snapshot_values(row) if isinstance(row, Doc) else row)
			data[key] = copied
		elif isinstance(value, Doc):
			data[key] = snapshot_values(value)
		else:
			data[key] = value
	return data


def clone_doc(doc):
	fresh = Doc(doc.doctype, snapshot_values(doc))
	if doc.doctype == "Shipping Rule":
		bind_shipping_apply(fresh)
	return fresh


def remember(doc):
	# Persist a copy. Later edits to the caller's object do not change the
	# saved document unless save() / insert() / submit() runs again.
	fresh = clone_doc(doc)
	for index, existing in enumerate(STORE):
		if existing.doctype == fresh.doctype and existing.name == fresh.name:
			STORE[index] = fresh
			return
	STORE.append(fresh)


def find(doctype, name=None):
	if name is None and doctype in SINGLES:
		return clone_doc(SINGLES[doctype])
	for doc in STORE:
		if doc.doctype == doctype and (name is None or doc.name == name):
			return clone_doc(doc)
	raise DoesNotExistError("%s %s" % (doctype, name))


def match_filters(doc, filters):
	if not filters:
		return True
	for key, expected in filters.items():
		current = doc.get(key)
		if isinstance(expected, (list, tuple)):
			if not compare(current, expected[0], expected[1]):
				return False
		elif current != expected:
			return False
	return True


def install_frappe():
	frappe = types.ModuleType("frappe")
	frappe.whitelisted = []
	frappe.guest_methods = []
	frappe.xss_safe_methods = []
	frappe.flags = _dict()
	frappe.session = _dict(user=USER)

	class _Local(object):
		# A plain object so hasattr(local, "cookie_manager") is false unless a
		# request actually installed one. frappe.local is not an _dict.
		pass

	frappe.local = _Local()
	frappe.ValidationError = ValidationError
	frappe.PermissionError = PermissionError
	frappe.DoesNotExistError = DoesNotExistError
	frappe._dict = _dict
	frappe.form_dict = _dict()

	def _(message):
		return message

	def throw(message, exception=ValidationError, title=None, **kwargs):
		if isinstance(exception, type) and issubclass(exception, BaseException):
			raise exception(message)
		raise ValidationError(message)

	def whitelist(allow_guest=False, xss_safe=False, methods=None):
		def inner(fn):
			frappe.whitelisted.append(fn)
			if allow_guest:
				frappe.guest_methods.append(fn)
			return fn
		return inner

	def msgprint(message, raise_exception=None, **kwargs):
		if raise_exception:
			exception = raise_exception if isinstance(raise_exception, type) else ValidationError
			raise exception(message)

	frappe._ = _
	frappe.throw = throw
	frappe.whitelist = whitelist
	frappe.msgprint = msgprint
	frappe.get_system_settings = lambda key=None: None

	def render_template(path, context):
		return "rendered"

	frappe.render_template = render_template

	utils = types.ModuleType("frappe.utils")
	utils.cint = cint
	utils.flt = flt
	utils.cstr = cstr
	utils.rounded = rounded
	utils.nowdate = lambda: "2021-02-12"
	utils.getdate = lambda value=None: value or "2021-02-12"
	utils.get_fullname = lambda user=None: "Cart Customer"
	utils.scrub = lambda text: (text or "").replace(" ", "_").lower()
	def round_based_on_smallest_currency_fraction(value, currency, precision=2):
		# No Currency record in this fixture, so this is the frappe branch
		# where smallest_currency_fraction_value is empty (data.py:636-639).
		return flt(rounded(value), precision)
	utils.round_based_on_smallest_currency_fraction = round_based_on_smallest_currency_fraction
	utils.fmt_money = lambda value, currency=None: str(value)
	utils.sanitize_html = lambda value: value
	frappe.scrub = utils.scrub
	frappe.utils = utils
	nestedset = types.ModuleType("frappe.utils.nestedset")
	nestedset.get_root_of = lambda doctype: "All Territories"
	utils.nestedset = nestedset

	model = types.ModuleType("frappe.model")
	model.default_fields = (
		"doctype", "name", "owner", "creation", "modified", "modified_by",
		"parent", "parentfield", "parenttype", "idx", "docstatus")
	model.table_fields = ("Table", "Table MultiSelect")
	document_mod = types.ModuleType("frappe.model.document")

	class Document(object):
		pass

	document_mod.Document = Document
	model.document = document_mod

	defaults = types.ModuleType("frappe.defaults")
	defaults.get_global_default = lambda key: None

	database = types.ModuleType("frappe.database")

	def sql_list(query, *args, **kwargs):
		# Semantics of cart.get_shipping_rules:
		# enabled rules that have a Shipping Rule Country child for this country.
		if "tabShipping Rule" not in query or "disabled" not in query:
			raise AssertionError("unexpected sql_list: %s" % query)
		country = args[0] if args else kwargs.get("country")
		if isinstance(country, (list, tuple)):
			country = country[0]
		names = []
		for rule in [doc for doc in STORE if doc.doctype == "Shipping Rule"]:
			if cint(rule.disabled) == 1:
				continue
			for row in rule.get("countries") or []:
				if row.get("country") == country or getattr(row, "country", None) == country:
					names.append(rule.name)
					break
		return names

	def get_value(doctype, name, fieldname=None, as_dict=False, **kwargs):
		if doctype == "Shipping Rule" and isinstance(name, str) and fieldname and not isinstance(name, dict):
			doc = find(doctype, name)
		else:
			doc = None
			if isinstance(name, dict):
				matches = [row for row in STORE if row.doctype == doctype and match_filters(row, name)]
				doc = matches[0] if matches else None
			elif name is None or doctype in SINGLES:
				doc = SINGLES.get(doctype) or find(doctype, name)
			else:
				doc = find(doctype, name)
		if doc is None:
			return None
		fields = fieldname
		if isinstance(fields, str):
			return doc.get(fields)
		if not fields:
			return doc.name
		# frappe.database.database.get_value: one column returns the scalar,
		# several columns return the row, as_dict returns a dict.
		data = _dict((field, doc.get(field)) for field in fields)
		if as_dict:
			return data
		row = [data[field] for field in fields]
		return row[0] if len(row) == 1 else row

	def get_values(doctype, names, fieldname):
		return [[find(doctype, name).get(fieldname)] for name in names]

	def exists(doctype, name=None):
		try:
			if isinstance(name, dict):
				return any(row.doctype == doctype and match_filters(row, name) for row in STORE)
			find(doctype, name)
			return True
		except DoesNotExistError:
			return False

	def get_all(doctype, fields=None, filters=None, order_by=None, limit_page_length=None, **kwargs):
		if filters is None and "filters" in kwargs:
			filters = kwargs["filters"]
		rows = [row for row in STORE if row.doctype == doctype and match_filters(row, filters)]
		if order_by and "modified" in order_by:
			rows = list(reversed(rows))
		if limit_page_length:
			rows = rows[:limit_page_length]
		out = []
		for row in rows:
			if not fields or fields == "*":
				out.append(row)
				continue
			if isinstance(fields, str):
				fields = [part.strip() for part in fields.split(",")]
			item = _dict()
			for field in fields:
				item[field] = row.get(field)
			out.append(item)
		return out

	database.sql_list = sql_list
	database.get_value = get_value
	database.get_values = get_values
	database.exists = exists
	database.get_all = get_all
	def get_single_value(doctype, field):
		try:
			return get_value(doctype, None, field)
		except DoesNotExistError:
			return None

	database.get_single_value = get_single_value
	database.get_singles_value = get_single_value
	frappe.db = database

	def get_doc(*args, **kwargs):
		if args and isinstance(args[0], Doc):
			return args[0]
		if len(args) == 1 and isinstance(args[0], str):
			return find(args[0])
		if len(args) >= 2 and isinstance(args[0], str):
			return find(args[0], args[1])
		data = args[0] if args and isinstance(args[0], dict) else kwargs
		doc = Doc(data.get("doctype"), data)
		if doc.doctype == "Shipping Rule":
			bind_shipping_apply(doc)
		return doc

	def new_doc(doctype, parent_doc=None, parentfield=None, as_dict=False):
		doc = Doc(doctype)
		if parentfield:
			doc.parentfield = parentfield
		if parent_doc is not None:
			doc.parent_doc = parent_doc
		return doc

	frappe.get_doc = get_doc
	frappe.new_doc = new_doc
	frappe.get_cached_doc = get_doc
	frappe.get_cached_value = get_value
	frappe.get_all = get_all
	frappe.get_list = get_all

	contacts = types.ModuleType("frappe.contacts")
	address_pkg = types.ModuleType("frappe.contacts.doctype.address")
	address_mod = types.ModuleType("frappe.contacts.doctype.address.address")
	address_mod.get_address_display = lambda address: "displayed address"
	contact_pkg = types.ModuleType("frappe.contacts.doctype.contact")
	contact_mod = types.ModuleType("frappe.contacts.doctype.contact.contact")
	contact_mod.get_contact_name = lambda user=None: "CONTACT-1" if (user or frappe.session.user) == USER else None

	for name, module in {
		"frappe": frappe,
		"frappe.utils": utils,
		"frappe.utils.nestedset": nestedset,
		"frappe.model": model,
		"frappe.model.document": document_mod,
		"frappe.defaults": defaults,
		"frappe.database": database,
		"frappe.contacts": contacts,
		"frappe.contacts.doctype": types.ModuleType("frappe.contacts.doctype"),
		"frappe.contacts.doctype.address": address_pkg,
		"frappe.contacts.doctype.address.address": address_mod,
		"frappe.contacts.doctype.contact": contact_pkg,
		"frappe.contacts.doctype.contact.contact": contact_mod,
	}.items():
		sys.modules[name] = module

	six = types.ModuleType("six")
	six.string_types = (str,)
	six.iteritems = lambda mapping: mapping.items()
	sys.modules["six"] = six

	# frappe.handler.is_whitelisted at frappe 1d628d0a13. Guest is rejected
	# unless the method was registered with allow_guest. Logged-in users only
	# need the method to be whitelisted; no role check.
	handler_source = """
def is_whitelisted(method):
	if frappe.session['user'] == 'Guest':
		if (method not in frappe.guest_methods):
			frappe.throw(_("Not permitted"), frappe.PermissionError)
		if method not in frappe.xss_safe_methods:
			for key, value in frappe.form_dict.items():
				if isinstance(value, str):
					frappe.form_dict[key] = frappe.utils.sanitize_html(value)
	else:
		if not method in frappe.whitelisted:
			frappe.throw(_("Not permitted"), frappe.PermissionError)
"""
	namespace = {"frappe": frappe, "_": frappe._}
	exec(handler_source, namespace)
	frappe_handler = types.ModuleType("frappe.handler")
	frappe_handler.is_whitelisted = namespace["is_whitelisted"]
	sys.modules["frappe.handler"] = frappe_handler
	return frappe


def bind_shipping_apply(rule):
	for method_name in (
		"apply", "validate_countries", "add_shipping_rule_to_tax_table",
		"get_shipping_amount_from_rules"):
		method = getattr(SHIPPING_RULE_CLASS, method_name)

		def bound(*args, _method=method):
			return _method(rule, *args)

		setattr(rule, method_name, bound)
	return rule


def ensure_package(name, path=None):
	if name in sys.modules and path is None:
		return sys.modules[name]
	module = sys.modules.get(name) or types.ModuleType(name)
	module.__path__ = [path] if path else []
	module.__package__ = name
	sys.modules[name] = module
	if "." in name:
		parent, child = name.rsplit(".", 1)
		setattr(sys.modules[parent], child, module)
	return module


def load_source(module_name, path):
	spec = importlib.util.spec_from_file_location(module_name, path)
	module = importlib.util.module_from_spec(spec)
	sys.modules[module_name] = module
	spec.loader.exec_module(module)
	return module


def install_erpnext(frappe):
	global TAXES, SHIPPING_RULE_CLASS
	erpnext = ensure_package("erpnext", os.path.join(REPO_ROOT, "erpnext"))
	erpnext.get_company_currency = lambda company=None: "USD"
	erpnext.allow_regional = lambda fn: fn
	erpnext.regional_overrides = {}

	accounts_controller = types.ModuleType("erpnext.controllers.accounts_controller")
	controller_path = os.path.join(REPO_ROOT, "erpnext", "controllers", "accounts_controller.py")
	with open(controller_path, encoding="utf-8") as handle:
		source = handle.read()
	# Execute the real module-level helpers the tax calculator imports.
	extracted = []
	tree_start = source
	for name in ("validate_taxes_and_charges", "validate_inclusive_tax", "validate_conversion_rate"):
		marker = "def %s(" % name
		start = source.index(marker)
		# next top-level def
		rest = source[start + len(marker):]
		next_def = rest.find("\ndef ")
		chunk = source[start:start + len(marker) + (next_def if next_def != -1 else len(rest))]
		extracted.append(chunk)
	namespace = {
		"frappe": frappe,
		"cint": cint,
		"flt": flt,
		"throw": frappe.throw,
		"_": frappe._,
		"cstr": cstr,
	}
	exec("\n\n".join(extracted), namespace)
	for name in ("validate_taxes_and_charges", "validate_inclusive_tax", "validate_conversion_rate"):
		setattr(accounts_controller, name, namespace[name])
	sys.modules["erpnext.controllers"] = ensure_package("erpnext.controllers")
	sys.modules["erpnext.controllers.accounts_controller"] = accounts_controller

	for dotted, attrs in {
		"erpnext.stock.get_item_details": {"_get_item_tax_template": lambda *a, **k: []},
		"erpnext.accounts.doctype.pricing_rule.utils": {"get_applied_pricing_rules": lambda rules: []},
		"erpnext.accounts.doctype.journal_entry.journal_entry": {"get_exchange_rate": lambda *a, **k: 1},
	}.items():
		parts = dotted.split(".")
		for index in range(1, len(parts)):
			ensure_package(".".join(parts[:index]))
		module = types.ModuleType(dotted)
		for key, value in attrs.items():
			setattr(module, key, value)
		sys.modules[dotted] = module

	TAXES = load_source(
		"erpnext.controllers.taxes_and_totals",
		os.path.join(REPO_ROOT, "erpnext", "controllers", "taxes_and_totals.py"))

	with open(controller_path, encoding="utf-8") as handle:
		method_source = handle.read()
	start = method_source.index("\tdef apply_shipping_rule(")
	end = method_source.index("\tdef get_shipping_address(")
	shipping_end = method_source.index("\tdef set_advances(")
	methods = "class _Controller(object):\n" + method_source[start:shipping_end]
	method_ns = {"frappe": frappe}
	exec(methods, method_ns)
	controller = method_ns["_Controller"]
	Doc.apply_shipping_rule = controller.apply_shipping_rule
	Doc.get_shipping_address = controller.get_shipping_address

	shipping_module = load_source(
		"erpnext.accounts.doctype.shipping_rule.shipping_rule",
		os.path.join(REPO_ROOT, "erpnext", "accounts", "doctype", "shipping_rule", "shipping_rule.py"))
	SHIPPING_RULE_CLASS = shipping_module.ShippingRule

	party = types.ModuleType("erpnext.accounts.party")
	party.get_default_price_list = lambda customer: None
	party.set_taxes = lambda *args, **kwargs: None
	sys.modules["erpnext.accounts.party"] = party

	cart_settings_mod = types.ModuleType(
		"erpnext.shopping_cart.doctype.shopping_cart_settings.shopping_cart_settings")
	cart_settings_mod.get_shopping_cart_settings = lambda: find("Shopping Cart Settings")
	for dotted in (
		"erpnext.shopping_cart",
		"erpnext.shopping_cart.doctype",
		"erpnext.shopping_cart.doctype.shopping_cart_settings",
	):
		ensure_package(dotted)
	sys.modules["erpnext.shopping_cart.doctype.shopping_cart_settings.shopping_cart_settings"] = cart_settings_mod

	accounts_utils = types.ModuleType("erpnext.accounts.utils")
	accounts_utils.get_account_name = lambda *args, **kwargs: None
	sys.modules["erpnext.accounts.utils"] = accounts_utils
	product = types.ModuleType("erpnext.utilities.product")
	product.get_qty_in_stock = lambda *args, **kwargs: None
	ensure_package("erpnext.utilities")
	sys.modules["erpnext.utilities.product"] = product

	selling = types.ModuleType("erpnext.controllers.selling_controller")

	class SellingController(object):
		pass

	selling.SellingController = SellingController
	sys.modules["erpnext.controllers.selling_controller"] = selling

	mapper = load_source(
		"frappe.model.mapper",
		os.path.join(os.path.dirname(__file__), "_v13_mapped_doc.py"))
	sys.modules["frappe.model"].mapper = mapper

	quotation = load_source(
		"erpnext.selling.doctype.quotation.quotation",
		os.path.join(REPO_ROOT, "erpnext", "selling", "doctype", "quotation", "quotation.py"))
	quotation.get_mapped_doc = mapper.get_mapped_doc

	cart = load_source(
		"erpnext.shopping_cart.cart",
		os.path.join(REPO_ROOT, "erpnext", "shopping_cart", "cart.py"))
	return cart, quotation, frappe


def shipping_lines(doc):
	return [row for row in (doc.get("taxes") or []) if row.get("charge_type") == "Actual"]


def build_world(frappe):
	del STORE[:]
	SINGLES.clear()
	base = os.path.join(REPO_ROOT, "erpnext")
	METAS.clear()
	METAS.update({
		"Quotation": load_meta("Quotation", os.path.join(base, "selling/doctype/quotation/quotation.json")),
		"Sales Order": load_meta("Sales Order", os.path.join(base, "selling/doctype/sales_order/sales_order.json")),
		"Quotation Item": load_meta("Quotation Item", os.path.join(base, "selling/doctype/quotation_item/quotation_item.json")),
		"Sales Order Item": load_meta("Sales Order Item", os.path.join(base, "selling/doctype/sales_order_item/sales_order_item.json")),
		"Sales Taxes and Charges": load_meta(
			"Sales Taxes and Charges",
			os.path.join(base, "accounts/doctype/sales_taxes_and_charges/sales_taxes_and_charges.json")),
		"Sales Team": load_meta("Sales Team", os.path.join(base, "selling/doctype/sales_team/sales_team.json")),
		"Payment Schedule": load_meta(
			"Payment Schedule", os.path.join(base, "accounts/doctype/payment_schedule/payment_schedule.json")),
		"Shipping Rule": Meta("Shipping Rule", []),
		"Address": Meta("Address", [Field({"fieldname": "country", "fieldtype": "Link", "options": "Country"})]),
	})

	settings = Doc("Shopping Cart Settings", {
		"name": "Shopping Cart Settings",
		"enabled": 1,
		"enable_checkout": 0,
		"company": "_Test Company",
		"price_list": "_Test Price List",
		"allow_items_not_in_stock": 1,
		"default_customer_group": "Individual",
		"quotation_series": "QTN-CART-",
	})
	SINGLES["Shopping Cart Settings"] = settings
	remember(settings)

	customer = Doc("Customer", {
		"name": CUSTOMER,
		"customer_name": "Cart Customer",
		"customer_group": "Individual",
	})
	remember(customer)
	contact = Doc("Contact", {"name": "CONTACT-1", "email_id": USER})
	link = Doc("Dynamic Link", {
		"link_doctype": "Customer",
		"link_name": CUSTOMER,
		"parent": ADDRESS,
		"parenttype": "Address",
	})
	contact.links = []
	contact.append("links", {"doctype": "Dynamic Link", "link_doctype": "Customer", "link_name": CUSTOMER})
	remember(contact)
	remember(link)

	address = Doc("Address", {
		"name": ADDRESS,
		"address_type": "Shipping",
		"country": "Germany",
		"address_title": "Home",
	})
	address.display = "Germany"
	remember(address)
	remember(Doc("Dynamic Link", {
		"name": "DL-1",
		"parent": ADDRESS,
		"parenttype": "Address",
		"link_doctype": "Customer",
		"link_name": CUSTOMER,
	}))
	remember(Doc("Item", {
		"name": ITEM,
		"item_code": ITEM,
		"thumbnail": None,
		"website_image": None,
		"description": "Item",
		"route": "web-item",
	}))

	def add_rule(name, amount, countries, disabled=0, rule_type="Selling"):
		rule = Doc("Shipping Rule", {
			"name": name,
			"label": name,
			"disabled": disabled,
			"shipping_rule_type": rule_type,
			"calculate_based_on": "Fixed",
			"shipping_amount": amount,
			"account": "Freight - %s" % name,
			"cost_center": "Main - TC",
			"company": "_Test Company",
		})
		for country in countries:
			rule.append("countries", {"doctype": "Shipping Rule Country", "country": country})
		bind_shipping_apply(rule)
		remember(rule)
		return rule

	add_rule(ALLOWED_RULE, ALLOWED_AMOUNT, ["Germany"], disabled=0)
	add_rule(DISABLED_RULE, ATTACK_AMOUNT, ["Germany"], disabled=1)
	add_rule(UNRESTRICTED_RULE, ATTACK_AMOUNT, [], disabled=0)
	add_rule(OTHER_COUNTRY_RULE, ATTACK_AMOUNT, ["France"], disabled=0)


def persisted_quotation():
	rows = [doc for doc in STORE if doc.doctype == "Quotation" and doc.docstatus == 0]
	if not rows:
		raise AssertionError("no open cart quotation was saved")
	return clone_doc(rows[-1])


def assert_allowed_shipping(test, doc):
	lines = shipping_lines(doc)
	test.assertEqual(
		[(line.description, line.tax_amount, doc.get("shipping_rule")) for line in lines],
		[(ALLOWED_RULE, ALLOWED_AMOUNT, ALLOWED_RULE)],
		"shipping charge on %s is %s rule %s" % (
			doc.doctype,
			[(line.description, line.tax_amount) for line in lines],
			doc.get("shipping_rule")))


class ShippingChargeBypassTest(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.frappe = install_frappe()
		cls.cart, cls.quotation, cls.frappe = install_erpnext(cls.frappe)

	def setUp(self):
		build_world(self.frappe)
		self.frappe.session.user = USER
		self.frappe.session["user"] = USER
		# Establish the country rate the same way the cart does: add an item,
		# then set the German shipping address. The empty rule is replaced by
		# the only enabled rule for Germany.
		self.cart.update_cart(ITEM, 1)
		self.cart.update_cart_address("shipping", ADDRESS)
		assert_allowed_shipping(self, persisted_quotation())

	def test_guest_is_rejected_and_customer_is_not(self):
		handler = sys.modules["frappe.handler"]
		self.frappe.session["user"] = "Guest"
		with self.assertRaises(PermissionError):
			handler.is_whitelisted(self.cart.apply_shipping_rule)
		self.frappe.session["user"] = USER
		self.frappe.session.user = USER
		handler.is_whitelisted(self.cart.apply_shipping_rule)
		self.assertIn(self.cart.apply_shipping_rule, self.frappe.whitelisted)
		self.assertNotIn(self.cart.apply_shipping_rule, self.frappe.guest_methods)

	def test_allowed_rule_is_charged(self):
		self.cart.apply_shipping_rule(ALLOWED_RULE)
		assert_allowed_shipping(self, persisted_quotation())

	def test_disabled_rule_cannot_reduce_shipping(self):
		self._reject(DISABLED_RULE)

	def test_rule_with_no_countries_cannot_reduce_shipping(self):
		self._reject(UNRESTRICTED_RULE)

	def test_rule_for_another_country_cannot_reduce_shipping(self):
		self._reject(OTHER_COUNTRY_RULE)

	def test_missing_rule_cannot_reduce_shipping(self):
		self._reject("Not A Real Shipping Rule")

	def test_update_cart_does_not_apply_a_disallowed_stored_rule(self):
		# The same allow-list skip is in _apply_shipping_rule, which update_cart
		# and update_cart_address call. Seeding the field is the value
		# apply_shipping_rule writes before that function runs.
		quotation = persisted_quotation()
		quotation.shipping_rule = DISABLED_RULE
		remember(quotation)
		try:
			self.cart.update_cart(ITEM, 2)
		except (ValidationError, PermissionError, DoesNotExistError):
			pass
		assert_allowed_shipping(self, persisted_quotation())
		quotation = persisted_quotation()
		quotation.shipping_rule = UNRESTRICTED_RULE
		remember(quotation)
		try:
			self.cart.update_cart_address("shipping", ADDRESS)
		except (ValidationError, PermissionError, DoesNotExistError):
			pass
		assert_allowed_shipping(self, persisted_quotation())

	def test_place_order_charges_the_country_rate_after_bypass_attempt(self):
		for rule_name in (DISABLED_RULE, UNRESTRICTED_RULE, OTHER_COUNTRY_RULE):
			build_world(self.frappe)
			self.frappe.session.user = USER
			self.frappe.session["user"] = USER
			self.cart.update_cart(ITEM, 1)
			self.cart.update_cart_address("shipping", ADDRESS)
			try:
				self.cart.apply_shipping_rule(rule_name)
			except (ValidationError, PermissionError, DoesNotExistError):
				pass
			assert_allowed_shipping(self, persisted_quotation())
			sales_order_name = self.cart.place_order()
			sales_order = find("Sales Order", sales_order_name)
			self.assertEqual(sales_order.docstatus, 1)
			assert_allowed_shipping(self, sales_order)

	def _reject(self, rule_name):
		try:
			self.cart.apply_shipping_rule(rule_name)
		except (ValidationError, PermissionError, DoesNotExistError):
			pass
		saved = persisted_quotation()
		self.assertNotEqual(saved.shipping_rule, rule_name)
		assert_allowed_shipping(self, saved)
		# A refusal must not leave the attacker's amount on the saved cart.
		for line in shipping_lines(saved):
			self.assertNotEqual(line.description, rule_name)
			self.assertNotEqual(line.tax_amount, ATTACK_AMOUNT)


if __name__ == "__main__":
	unittest.main(verbosity=2)
