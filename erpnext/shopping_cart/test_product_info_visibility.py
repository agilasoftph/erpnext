# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Guest product-info visibility.

These tests describe the response a visitor is allowed to receive from the
shopping-cart product lookup. They fail while price and website-warehouse
quantity are returned for items the storefront is configured to hide.

Run in a fresh interpreter:

    python3 -m unittest erpnext.shopping_cart.test_product_info_visibility
"""

from __future__ import unicode_literals

import json
import sys
import types
import unittest
from datetime import date


HIDDEN_ITEM = "HIDDEN-SKU"
PUBLIC_ITEM = "PUBLIC-SKU"
VARIANT_ITEM = "HIDDEN-VARIANT"
TEMPLATE_ITEM = "HIDDEN-TEMPLATE"
HIDDEN_RATE = 4242.75
PUBLIC_RATE = 19.5
HIDDEN_QTY = 17.5
PUBLIC_QTY = 8.25
PRICE_LIST = "Standard Selling"
WAREHOUSE = "Stores - WC"


def _install_frappe_stub():
	if "frappe" in sys.modules and not getattr(sys.modules["frappe"], "_product_info_visibility_stub", False):
		raise RuntimeError("Run this module in a fresh interpreter so it can load the product-info modules under test.")

	frappe = types.ModuleType("frappe")
	frappe.__path__ = []
	frappe.__package__ = "frappe"
	frappe._product_info_visibility_stub = True

	class _dict(dict):
		# frappe/__init__.py _dict: missing attributes read as None.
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

	class Local(object):
		def __getattr__(self, key):
			raise AttributeError(key)

	class Cache(object):
		def __init__(self):
			self._data = {}

		def hget(self, key, field):
			return self._data.get((key, field))

		def hset(self, key, field, value):
			self._data[(key, field)] = value

		def hdel(self, key, field):
			self._data.pop((key, field), None)

		def get_value(self, key):
			return self._data.get(("value", key))

		def set_value(self, key, value):
			self._data[("value", key)] = value

	class Doc(object):
		def __init__(self, doctype=None):
			self.__dict__["doctype"] = doctype
			self.__dict__["flags"] = _dict()
			self.__dict__["name"] = None

		def __setattr__(self, key, value):
			self.__dict__[key] = value

		def __getattr__(self, key):
			if key.startswith("_"):
				raise AttributeError(key)
			return None

		def get(self, key, default=None):
			if isinstance(key, dict):
				rows = []
				for child_field in ("items", "taxes", "links", "email_ids"):
					for row in self.__dict__.get(child_field) or []:
						if all(row.get(k) == v for k, v in key.items()):
							rows.append(row)
				return rows
			if key in self.__dict__:
				return self.__dict__[key]
			if key in ("items", "taxes", "links", "email_ids"):
				return []
			return default

		def update(self, values):
			for key, value in values.items():
				setattr(self, key, value)
			return self

		def set(self, key, value):
			setattr(self, key, value)
			return self

		def append(self, field, value):
			rows = self.__dict__.setdefault(field, [])
			row = _dict(value) if isinstance(value, dict) else value
			rows.append(row)
			return row

		def insert(self, ignore_permissions=False):
			if not self.name:
				self.name = "{0}-{1}".format(self.doctype, len(DB.inserted) + 1)
			DB.add(self)
			DB.inserted.append(self.doctype)
			return self

		def run_method(self, method, *args, **kwargs):
			fn = getattr(self, method, None)
			if callable(fn):
				return fn(*args, **kwargs)
			return None

		def set_missing_values(self, *args, **kwargs):
			return None

		def calculate_taxes_and_totals(self, *args, **kwargs):
			return None

		def set_price_list_and_item_details(self, *args, **kwargs):
			return None

		def append_taxes_from_master(self, *args, **kwargs):
			return None

		def apply_shipping_rule(self, *args, **kwargs):
			return None

		def as_dict(self):
			return _dict(self.__dict__)

	class Database(object):
		def __init__(self):
			self.rows = {}
			self.singles = {}
			self.inserted = []
			self.defaults = {}

		def reset_inserts(self):
			self.inserted = []

		def add(self, doc):
			self.rows.setdefault(doc.doctype, []).append(doc)
			if doc.name and doc.name == doc.doctype:
				self.singles[doc.doctype] = doc

		def add_row(self, doctype, **fields):
			doc = Doc(doctype)
			doc.update(fields)
			if not doc.name:
				doc.name = fields.get("name") or fields.get("item_code") or "{0}-{1}".format(doctype, len(self.rows.get(doctype, [])) + 1)
			self.add(doc)
			return doc

		def _match(self, doc, filters):
			if filters is None:
				return True
			if isinstance(filters, str):
				return doc.name == filters or doc.get("item_code") == filters
			if isinstance(filters, dict):
				for key, expected in filters.items():
					actual = doc.get(key)
					if isinstance(expected, (list, tuple)) and expected:
						op = expected[0]
						value = expected[1] if len(expected) > 1 else None
						if op == "=" and actual != value:
							return False
						if op == "in" and actual not in value:
							return False
						if op == "like":
							needle = str(value).strip("%")
							if needle not in str(actual or ""):
								return False
					elif actual != expected:
						return False
				return True
			if isinstance(filters, list):
				for condition in filters:
					if isinstance(condition, (list, tuple)):
						field, op, value = condition[-3], condition[-2], condition[-1]
						actual = doc.get(field)
						if op in ("=", "==") and actual != value:
							return False
						if op == "in" and actual not in value:
							return False
					elif isinstance(condition, dict) and not self._match(doc, condition):
						return False
				return True
			return False

		def _or_match(self, doc, or_filters):
			if not or_filters:
				return True
			return any(self._match(doc, {condition[0]: (condition[1], condition[2])}) for condition in or_filters)

		def get_value(self, doctype, filters=None, fieldname="name", ignore=None, as_dict=False, cache=False, **kwargs):
			fields = fieldname
			if fields != "*" and isinstance(fields, str):
				fields = [fields]
			row = self._first(doctype, filters)
			if row is None:
				return None
			if as_dict:
				if fields == "*":
					return _dict({k: row.get(k) for k in row.__dict__ if not k.startswith("_")})
				return _dict({field: row.get(field) for field in fields})
			values = [row.get(field) for field in fields] if isinstance(fields, (list, tuple)) else [row.get(fields)]
			if len(values) > 1:
				return tuple(values)
			return values[0]

		def _first(self, doctype, filters):
			if filters is None or filters == doctype:
				return self.singles.get(doctype)
			for doc in self.rows.get(doctype, []):
				if self._match(doc, filters):
					return doc
			return None

		def exists(self, doctype, name=None):
			if name is None:
				return bool(self.rows.get(doctype))
			return self._first(doctype, name) is not None

		def get_default(self, key):
			return self.defaults.get(key)

		def get_all(self, doctype, *args, **kwargs):
			return get_all(doctype, *args, **kwargs)

		def sql(self, query, values=None, as_dict=0, **kwargs):
			compact = " ".join(query.split()).lower()
			if "from tabbin" in compact or "from `tabbin`" in compact:
				item_code, warehouse = values
				qty = 0
				found = False
				for bin_row in self.rows.get("Bin", []):
					if bin_row.item_code == item_code and bin_row.warehouse == warehouse:
						found = True
						raw = (
							float(bin_row.actual_qty or 0)
							- float(bin_row.reserved_qty or 0)
							- float(bin_row.reserved_qty_for_production or 0)
							- float(bin_row.reserved_qty_for_sub_contract or 0)
						)
						factor = 1
						item = self._first("Item", item_code)
						if item and item.sales_uom:
							for conv in self.rows.get("UOM Conversion Detail", []):
								if conv.parent == item_code and conv.uom == item.sales_uom and conv.conversion_factor:
									factor = float(conv.conversion_factor)
						qty = max(raw, 0) / factor
				return [(qty,)] if found else []
			if "uom conversion detail" in compact:
				item_code = values[0] if isinstance(values, (list, tuple)) else values
				item = self._first("Item", item_code)
				if not item or not item.sales_uom:
					return []
				for conv in self.rows.get("UOM Conversion Detail", []):
					if conv.parent == item_code and conv.uom == item.sales_uom:
						return [(conv.conversion_factor,)]
				return []
			if "tabcurrency exchange" in compact or "shipping rule" in compact:
				return []
			raise AssertionError("Unhandled SQL in product-info path: {0}".format(compact[:180]))

		@staticmethod
		def escape(value, percent=True):
			return "'{0}'".format(str(value).replace("'", "''"))

	DB = Database()

	def cint(value):
		# frappe/utils/data.py cint
		try:
			return int(float(value))
		except Exception:
			return 0

	def flt(value, precision=None):
		# frappe/utils/data.py flt, without the comma/rounding branch these tests do not hit.
		if isinstance(value, str):
			value = value.replace(",", "")
		try:
			return float(value)
		except Exception:
			return 0.0

	def fmt_money(amount, precision=None, currency=None):
		# Numeric amount stays visible. The real formatter also reads number format;
		# these tests assert the price object is omitted, not a particular currency mask.
		return "{0} {1}".format(flt(amount), currency or "").strip()

	def cstr(value, encoding="utf-8"):
		if value is None:
			return ""
		return str(value)

	def getdate(value=None):
		return value or date.today().isoformat()

	def nowdate():
		return date.today().isoformat()

	def get_fullname(user=None):
		# frappe/utils/__init__.py get_fullname
		if not user:
			user = frappe.session.user
		if not hasattr(frappe.local, "fullnames"):
			frappe.local.fullnames = {}
		if not frappe.local.fullnames.get(user):
			person = DB.get_value("User", user, ["first_name", "last_name"], as_dict=True)
			if person:
				frappe.local.fullnames[user] = " ".join(filter(None, [person.get("first_name"), person.get("last_name")])) or user
			else:
				frappe.local.fullnames[user] = user
		return frappe.local.fullnames.get(user)

	def _(msg, lang=None, context=None):
		return msg

	def throw(msg, exc=Exception, **kwargs):
		raise exc(msg)

	def msgprint(msg, raise_exception=False, **kwargs):
		if raise_exception:
			exc = raise_exception if isinstance(raise_exception, type) else Exception
			raise exc(msg)

	def whitelist(allow_guest=False, xss_safe=False, methods=None):
		# frappe/__init__.py whitelist: register the function for /api/method.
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

	def parse_json(val):
		# frappe/utils/__init__.py parse_json
		if isinstance(val, str):
			val = json.loads(val)
		if isinstance(val, dict) and not isinstance(val, _dict):
			val = _dict(val)
		return val

	def sanitize_html(html, linkify=False):
		# frappe/utils/html_utils.py sanitize_html: JSON and strings with no tag are returned unchanged.
		if not isinstance(html, str):
			return html
		try:
			json.loads(html)
			return html
		except Exception:
			pass
		if "<" not in html:
			return html
		raise AssertionError("These tests do not send HTML in guest arguments.")

	def get_newargs(fn, kwargs):
		# frappe/__init__.py get_newargs
		import inspect
		fnargs = inspect.getfullargspec(fn).args
		varkw = inspect.getfullargspec(fn).varkw
		newargs = {}
		for key in kwargs:
			if (key in fnargs) or varkw:
				newargs[key] = kwargs.get(key)
		newargs.pop("ignore_permissions", None)
		newargs.pop("flags", None)
		return newargs

	def call(fn, *args, **kwargs):
		if isinstance(fn, str):
			fn = get_attr(fn)
		return fn(*args, **get_newargs(fn, kwargs))

	def get_attr(method_string):
		# frappe/__init__.py get_attr, with erpnext installed on the site under test.
		app_name = method_string.split(".")[0]
		if app_name not in get_installed_apps():
			raise ImportError("App {0} is not installed".format(app_name))
		modulename = ".".join(method_string.split(".")[:-1])
		methodname = method_string.split(".")[-1]
		__import__(modulename, fromlist=[methodname])
		return getattr(sys.modules[modulename], methodname)

	def get_installed_apps():
		return ["frappe", "erpnext"]

	def _swap_fields_and_filters(fields, filters):
		# frappe/model/db_query.py execute swaps positional fields and filters.
		if isinstance(fields, dict) or (isinstance(fields, list) and fields and isinstance(fields[0], list)):
			filters, fields = fields, filters
		elif fields and isinstance(filters, list) and len(filters) > 1 and isinstance(filters[0], str):
			filters, fields = fields, filters
		return fields, filters

	def get_all(doctype, *args, **kwargs):
		kwargs["ignore_permissions"] = True
		fields = kwargs.pop("fields", None)
		filters = kwargs.pop("filters", None)
		if args:
			fields = args[0] if fields is None else fields
			if len(args) > 1:
				filters = args[1]
			fields, filters = _swap_fields_and_filters(fields, filters)
			# execute(query, fields, filters) receives the dict first when callers pass filters positionally
			# through get_all(doctype, filters, fields). The swap above restores that order.
		or_filters = kwargs.get("or_filters")
		as_list = kwargs.get("as_list")
		limit = kwargs.get("limit", kwargs.get("limit_page_length"))
		start = kwargs.get("start") or kwargs.get("limit_start") or 0
		matched = []
		for doc in DB.rows.get(doctype, []):
			if DB._match(doc, filters) and DB._or_match(doc, or_filters):
				matched.append(doc)
		if start:
			matched = matched[int(start):]
		if limit:
			matched = matched[:int(limit)]
		if not fields:
			fields = ["name"]
		rows = []
		for doc in matched:
			if as_list:
				rows.append(tuple(doc.get(field) for field in fields))
			else:
				rows.append(_dict({field: doc.get(field) for field in fields}))
		return rows

	def get_list(doctype, *args, **kwargs):
		return get_all(doctype, *args, **kwargs)

	def get_doc(arg1, arg2=None, **kwargs):
		if isinstance(arg1, dict):
			doc = Doc(arg1.get("doctype"))
			doc.update(arg1)
			return doc
		if arg2 is None or arg2 == arg1:
			doc = DB.singles.get(arg1)
			if doc is None:
				raise KeyError(arg1)
			return doc
		doc = DB._first(arg1, arg2)
		if doc is None:
			raise KeyError((arg1, arg2))
		return doc

	def get_cached_doc(doctype, name=None):
		return get_doc(doctype, name)

	def get_cached_value(doctype, name, fieldname, as_dict=False):
		doc = get_cached_doc(doctype, name)
		if isinstance(fieldname, str):
			return doc.get(fieldname)
		values = [doc.get(field) for field in fieldname]
		if as_dict:
			return _dict(zip(fieldname, values))
		return values

	def new_doc(doctype):
		return Doc(doctype)

	def cache():
		return frappe.local.cache_obj

	local = Local()
	local.cache_obj = Cache()
	local.session = _dict(user="Guest")
	local.form_dict = _dict()
	local.flags = _dict()
	frappe.local = local
	frappe.session = local.session
	frappe.form_dict = local.form_dict
	frappe.flags = local.flags
	frappe._dict = _dict
	frappe.whitelist = whitelist
	frappe.whitelisted = []
	frappe.guest_methods = []
	frappe.xss_safe_methods = []
	frappe.allowed_http_methods_for_whitelisted_func = {}
	frappe.get_all = get_all
	frappe.get_list = get_list
	frappe.get_doc = get_doc
	frappe.get_cached_doc = get_cached_doc
	frappe.get_cached_value = get_cached_value
	frappe.new_doc = new_doc
	frappe.call = call
	frappe.get_attr = get_attr
	frappe.get_installed_apps = get_installed_apps
	frappe.cache = cache
	frappe.throw = throw
	frappe.msgprint = msgprint
	frappe._ = _
	frappe.parse_json = parse_json
	frappe.db = DB
	frappe.ValidationError = type("ValidationError", (Exception,), {})
	frappe.PermissionError = type("PermissionError", (Exception,), {})
	frappe.Redirect = type("Redirect", (Exception,), {})
	frappe.DoesNotExistError = type("DoesNotExistError", (Exception,), {})

	utils = types.ModuleType("frappe.utils")
	utils.__package__ = "frappe"
	utils.cint = cint
	utils.flt = flt
	utils.fmt_money = fmt_money
	utils.cstr = cstr
	utils.getdate = getdate
	utils.nowdate = nowdate
	utils.get_fullname = get_fullname
	utils.comma_and = lambda values, add_quotes=True: ", ".join(str(v) for v in values)
	utils.get_datetime = lambda value=None: value
	utils.get_datetime_str = lambda value=None: "" if value is None else str(value)
	utils.now_datetime = lambda: "2026-12-12 00:00:00"
	utils.sanitize_html = sanitize_html
	utils.parse_json = parse_json
	sys.modules["frappe.utils"] = utils

	model = types.ModuleType("frappe.model")
	model.__path__ = []
	model.__package__ = "frappe.model"
	document = types.ModuleType("frappe.model.document")
	document.__package__ = "frappe.model"

	class Document(Doc):
		def __init__(self, *args, **kwargs):
			super(Document, self).__init__(args[0] if args else kwargs.get("doctype"))

	document.Document = Document
	sys.modules["frappe.model"] = model
	sys.modules["frappe.model.document"] = document

	defaults = types.ModuleType("frappe.defaults")
	defaults.__package__ = "frappe"
	sys.modules["frappe.defaults"] = defaults

	nestedset = types.ModuleType("frappe.utils.nestedset")
	nestedset.__package__ = "frappe.utils"
	nestedset.get_root_of = lambda doctype: "All Territories"
	sys.modules["frappe.utils.nestedset"] = nestedset

	def get_contact_name(email_id):
		# frappe/contacts/doctype/contact/contact.py get_contact_name
		contact = get_list("Contact Email", filters={"email_id": email_id}, fields=["parent"], limit=1)
		return contact[0].parent if contact else None

	address = types.ModuleType("frappe.contacts.doctype.address.address")
	address.get_address_display = lambda *args, **kwargs: ""
	contact = types.ModuleType("frappe.contacts.doctype.contact.contact")
	contact.get_contact_name = get_contact_name
	for name, module in (
		("frappe.contacts", types.ModuleType("frappe.contacts")),
		("frappe.contacts.doctype", types.ModuleType("frappe.contacts.doctype")),
		("frappe.contacts.doctype.address", types.ModuleType("frappe.contacts.doctype.address")),
		("frappe.contacts.doctype.contact", types.ModuleType("frappe.contacts.doctype.contact")),
	):
		module.__path__ = []
		module.__package__ = name
		sys.modules[name] = module
	sys.modules["frappe.contacts.doctype.address.address"] = address
	sys.modules["frappe.contacts.doctype.contact.contact"] = contact

	sys.modules["frappe"] = frappe
	frappe.utils = utils

	# Keep the real product modules on the path that returns price and quantity.
	repo_root = __file__.rsplit("/erpnext/shopping_cart/", 1)[0]
	if repo_root not in sys.path:
		sys.path.insert(0, repo_root)

	def preload(name, path=None):
		module = types.ModuleType(name)
		module.__package__ = name
		module.__path__ = [path] if path else []
		sys.modules[name] = module
		return module

	accounts_utils = types.ModuleType("erpnext.accounts.utils")
	accounts_utils.__package__ = "erpnext.accounts"
	accounts_utils.get_account_name = lambda *args, **kwargs: None

	def get_default_price_list(party):
		# erpnext/accounts/party.py get_default_price_list
		if party.get("default_price_list"):
			return party.default_price_list
		if party.doctype == "Customer":
			price_list = frappe.get_cached_value("Customer Group", party.customer_group, "default_price_list")
			if price_list:
				return price_list
		return None

	def set_taxes(*args, **kwargs):
		return None

	party = types.ModuleType("erpnext.accounts.party")
	party.__package__ = "erpnext.accounts"
	party.get_default_price_list = get_default_price_list
	party.set_taxes = set_taxes

	def get_pricing_rule_for_item(args, price_list_rate=0, doc=None, for_validate=False):
		# No pricing rules are stored. pricing_rule.py returns item details
		# without pricing_rule_for in that case, and product.get_price leaves the Item Price rate.
		return _dict({"has_margin": False, "name": args.get("name") if hasattr(args, "get") else None})

	pricing_rule = types.ModuleType("erpnext.accounts.doctype.pricing_rule.pricing_rule")
	pricing_rule.__package__ = "erpnext.accounts.doctype.pricing_rule"
	pricing_rule.get_pricing_rule_for_item = get_pricing_rule_for_item

	def get_batch_qty(batch_no=None, warehouse=None, item_code=None, posting_date=None, posting_time=None):
		# batch.py get_batch_qty sums Stock Ledger Entry. These items have no batches.
		return 0

	batch = types.ModuleType("erpnext.stock.doctype.batch.batch")
	batch.__package__ = "erpnext.stock.doctype.batch"
	batch.get_batch_qty = get_batch_qty

	for name in (
		"erpnext.accounts",
		"erpnext.accounts.doctype",
		"erpnext.accounts.doctype.pricing_rule",
		"erpnext.stock",
		"erpnext.stock.doctype",
		"erpnext.stock.doctype.batch",
	):
		preload(name)
	sys.modules["erpnext.accounts.utils"] = accounts_utils
	sys.modules["erpnext.accounts.party"] = party
	sys.modules["erpnext.accounts.doctype.pricing_rule.pricing_rule"] = pricing_rule
	sys.modules["erpnext.stock.doctype.batch.batch"] = batch
	preload("erpnext.utilities", repo_root + "/erpnext/utilities")

	return frappe, DB


frappe, DB = _install_frappe_stub()

from erpnext.shopping_cart.product_info import get_product_info_for_website, set_product_info_for_website
from erpnext.shopping_cart.product_query import ProductQuery
from erpnext.portal.product_configurator.utils import get_next_attribute_and_values


def _is_whitelisted(method):
	# frappe/handler.py is_whitelisted
	if frappe.session["user"] == "Guest":
		if method not in frappe.guest_methods:
			raise frappe.PermissionError("Not permitted")
		if method not in frappe.xss_safe_methods:
			for key, value in list(frappe.form_dict.items()):
				if isinstance(value, str):
					frappe.form_dict[key] = frappe.utils.sanitize_html(value)
	elif method not in frappe.whitelisted:
		raise frappe.PermissionError("Not permitted")


def dispatch_guest_get(method_path, query):
	"""Guest GET /api/method/{method_path}.

	Follows frappe/app.py (path under /api/), frappe/api.py handle (call == method),
	and frappe/handler.py execute_cmd for a request with no Authorization header.
	LoginManager turns a request with no session into Guest (frappe/auth.py).
	GET does not require a CSRF token (HTTPRequest.validate_csrf_token).
	"""
	if frappe.session.user != "Guest":
		raise AssertionError("dispatch_guest_get only models an anonymous session")
	parts = ("api/method/" + method_path).split("/", 3)
	call_name = parts[1]
	if call_name != "method":
		raise AssertionError("expected /api/method dispatcher")
	# No Authorization header: frappe/api.py validate_auth returns immediately.
	frappe.local.form_dict = frappe._dict(query)
	frappe.form_dict = frappe.local.form_dict
	frappe.local.form_dict.cmd = parts[2]
	method = frappe.get_attr(frappe.local.form_dict.cmd)
	if "GET" not in frappe.allowed_http_methods_for_whitelisted_func[method]:
		raise frappe.PermissionError("Not permitted")
	_is_whitelisted(method)
	return frappe.call(method, **frappe.form_dict)


def _contains_number(value, number):
	if value is None:
		return False
	if isinstance(value, bool):
		return False
	if isinstance(value, (int, float)) and abs(float(value) - float(number)) < 1e-9:
		return True
	if isinstance(value, str):
		return str(number) in value
	if isinstance(value, dict):
		return any(_contains_number(item, number) for item in value.values())
	if isinstance(value, (list, tuple)):
		return any(_contains_number(item, number) for item in value)
	get = getattr(value, "__dict__", None)
	if isinstance(get, dict):
		return any(_contains_number(item, number) for key, item in get.items() if key != "flags")
	return False


def _published(show_in_website=0, show_variant_in_website=0):
	return {
		"show_in_website": show_in_website,
		"show_variant_in_website": show_variant_in_website,
	}


class TestProductInfoVisibility(unittest.TestCase):
	def setUp(self):
		DB.rows = {}
		DB.singles = {}
		DB.inserted = []
		DB.defaults = {"hide_currency_symbol": 0, "number_format": "#,###.##"}
		frappe.local.shopping_cart_settings = None
		frappe.local.fullnames = {}
		frappe.session.user = "Guest"
		self.settings = DB.add_row(
			"Shopping Cart Settings",
			name="Shopping Cart Settings",
			enabled=1,
			show_price=1,
			show_stock_availability=1,
			show_quantity_in_website=1,
			allow_items_not_in_stock=0,
			company="_Test Company",
			price_list=PRICE_LIST,
			default_customer_group="Individual",
			quotation_series="QTN-CART-",
		)
		DB.add_row("Products Settings", name="Products Settings", products_per_page=20, hide_variants=0)
		DB.add_row("Customer Group", name="Individual", default_price_list=None)
		DB.add_row("Price List", name=PRICE_LIST, currency="USD")
		DB.add_row("Currency", name="USD", symbol="$")
		DB.add_row("User", name="Guest", first_name="Guest", last_name=None)
		self._item(PUBLIC_ITEM, rate=PUBLIC_RATE, qty=PUBLIC_QTY, show_in_website=1)
		self._item(HIDDEN_ITEM, rate=HIDDEN_RATE, qty=HIDDEN_QTY, show_in_website=0, show_variant_in_website=0)

	def _item(self, item_code, rate, qty, variant_of=None, sales_uom=None, **flags):
		DB.add_row(
			"Item",
			name=item_code,
			item_code=item_code,
			item_name=item_code,
			variant_of=variant_of,
			is_stock_item=1,
			stock_uom="Nos",
			sales_uom=sales_uom,
			website_warehouse=WAREHOUSE,
			disabled=0,
			**flags,
		)
		DB.add_row("Item Price", price_list=PRICE_LIST, item_code=item_code, price_list_rate=rate, currency="USD")
		DB.add_row(
			"Bin",
			item_code=item_code,
			warehouse=WAREHOUSE,
			actual_qty=qty + 2,
			reserved_qty=2,
			reserved_qty_for_production=0,
			reserved_qty_for_sub_contract=0,
		)

	def _guest_product_info(self, item_code, skip_quotation_creation=None):
		query = {"item_code": item_code}
		if skip_quotation_creation is not None:
			query["skip_quotation_creation"] = skip_quotation_creation
		return dispatch_guest_get(
			"erpnext.shopping_cart.product_info.get_product_info_for_website",
			query,
		)

	def test_published_item_returns_selling_price_and_warehouse_quantity(self):
		response = self._guest_product_info(PUBLIC_ITEM)
		info = response.get("product_info") or {}
		price = info.get("price") or {}
		self.assertEqual(price.get("price_list_rate"), PUBLIC_RATE)
		self.assertTrue(_contains_number(info.get("stock_qty"), PUBLIC_QTY))
		self.assertFalse(_contains_number(response, HIDDEN_RATE))

	def test_guest_lookup_of_unpublished_item_omits_price_and_quantity(self):
		for skip in (None, "1"):
			DB.reset_inserts()
			response = self._guest_product_info(HIDDEN_ITEM, skip_quotation_creation=skip)
			self.assertFalse(
				_contains_number(response, HIDDEN_RATE),
				"unpublished item price returned for skip_quotation_creation={0}".format(skip),
			)
			self.assertFalse(
				_contains_number(response, HIDDEN_QTY),
				"unpublished item quantity returned for skip_quotation_creation={0}".format(skip),
			)
			info = (response or {}).get("product_info") if isinstance(response, dict) else None
			if info:
				self.assertFalse(info.get("price"))
				self.assertFalse(info.get("stock_qty"))

	def test_unpublished_lookup_does_not_create_records(self):
		before = list(DB.inserted)
		self._guest_product_info(HIDDEN_ITEM)
		self.assertEqual(DB.inserted, before)
		self._guest_product_info(HIDDEN_ITEM, skip_quotation_creation="1")
		self.assertEqual(DB.inserted, before)

	def test_show_price_off_omits_numeric_price_for_published_item(self):
		self.settings.show_price = 0
		frappe.local.shopping_cart_settings = None
		response = self._guest_product_info(PUBLIC_ITEM)
		self.assertFalse(_contains_number(response, PUBLIC_RATE))
		info = (response or {}).get("product_info") or {}
		self.assertFalse(info.get("price"))
		self.assertTrue(_contains_number(info.get("stock_qty"), PUBLIC_QTY))

	def test_show_quantity_off_omits_numeric_quantity_for_published_item(self):
		self.settings.show_quantity_in_website = 0
		frappe.local.shopping_cart_settings = None
		response = self._guest_product_info(PUBLIC_ITEM)
		info = (response or {}).get("product_info") or {}
		price = info.get("price") or {}
		self.assertEqual(price.get("price_list_rate"), PUBLIC_RATE)
		self.assertFalse(_contains_number(response, PUBLIC_QTY))
		self.assertFalse(info.get("stock_qty"))

	def test_variant_lookup_does_not_return_hidden_variant_price_or_quantity(self):
		self._item(TEMPLATE_ITEM, rate=11, qty=1, show_in_website=1, has_variants=1)
		self._item(
			VARIANT_ITEM,
			rate=HIDDEN_RATE,
			qty=HIDDEN_QTY,
			variant_of=TEMPLATE_ITEM,
			show_in_website=0,
			show_variant_in_website=0,
		)
		DB.add_row(
			"Item Variant Attribute",
			parent=TEMPLATE_ITEM,
			parenttype="Item",
			attribute="Color",
			idx=1,
		)
		DB.add_row(
			"Item Variant Attribute",
			parent=VARIANT_ITEM,
			variant_of=TEMPLATE_ITEM,
			attribute="Color",
			attribute_value="Red",
			idx=1,
		)
		DB.add_row("Item Attribute Value", parent="Color", attribute_value="Red", idx=1)
		self.settings.show_price = 1
		self.settings.show_quantity_in_website = 0
		frappe.local.shopping_cart_settings = None
		response = dispatch_guest_get(
			"erpnext.portal.product_configurator.utils.get_next_attribute_and_values",
			{"item_code": TEMPLATE_ITEM, "selected_attributes": json.dumps({"Color": "Red"})},
		)
		self.assertFalse(_contains_number(response, HIDDEN_RATE))
		self.assertFalse(_contains_number(response, HIDDEN_QTY))
		info = response.get("product_info") or {}
		self.assertFalse(info.get("price"))
		self.assertFalse(info.get("stock_qty"))

	def test_published_variant_still_returns_price_when_display_allows(self):
		self._item(TEMPLATE_ITEM, rate=11, qty=1, show_in_website=1)
		self._item(
			VARIANT_ITEM,
			rate=PUBLIC_RATE,
			qty=PUBLIC_QTY,
			variant_of=TEMPLATE_ITEM,
			show_in_website=0,
			show_variant_in_website=1,
		)
		response = self._guest_product_info(VARIANT_ITEM)
		info = response.get("product_info") or {}
		price = info.get("price") or {}
		self.assertEqual(price.get("price_list_rate"), PUBLIC_RATE)
		self.assertTrue(_contains_number(info.get("stock_qty"), PUBLIC_QTY))

	def test_set_product_info_omits_hidden_price_and_quantity(self):
		self.settings.show_price = 0
		self.settings.show_quantity_in_website = 0
		frappe.local.shopping_cart_settings = None
		item = frappe._dict({"item_code": PUBLIC_ITEM})
		set_product_info_for_website(item)
		self.assertFalse(_contains_number(item, PUBLIC_RATE))
		self.assertFalse(_contains_number(item, PUBLIC_QTY))
		self.assertFalse(item.get("price"))
		self.assertFalse(item.get("stock_qty"))
		self.assertFalse(item.get("price_stock_uom"))

	def test_product_query_omits_price_when_show_price_is_off(self):
		self.settings.show_price = 0
		frappe.local.shopping_cart_settings = None
		rows = ProductQuery().query()
		public_rows = [row for row in rows if row.item_code == PUBLIC_ITEM]
		self.assertTrue(public_rows)
		for row in public_rows:
			self.assertFalse(_contains_number(row, PUBLIC_RATE))
			self.assertFalse(row.get("formatted_price"))

	def test_cart_disabled_returns_no_product_info(self):
		self.settings.enabled = 0
		frappe.local.shopping_cart_settings = None
		response = self._guest_product_info(PUBLIC_ITEM)
		self.assertFalse(response)
		self.assertFalse(_contains_number(response, PUBLIC_RATE))


if __name__ == "__main__":
	unittest.main()
