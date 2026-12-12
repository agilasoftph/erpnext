# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Guest catalog queries must not probe Item columns that Products Settings
does not list as filters.

These tests fail while that allowlist is missing. A guest request that names
valuation_rate, last_purchase_rate, or another non-public Item column still
narrows the published catalog to the products whose stored value matches.
They pass once those field names are ignored and only configured filter
fields are applied.

Run:
    python -m unittest erpnext.shopping_cart.test_unrestricted_catalog_field_filters

MariaDB must be listening on /var/run/mysqld/mysqld.sock. The catalog query
builder below follows frappe DatabaseQuery at ed69bc0c66ff3a43eb3fe77fc762c0a5d2c671e6
and executes the resulting SQL on MariaDB, which is the database that driver
targets (Currency and Float are decimal(18,6)).
"""

from __future__ import unicode_literals

import json
import os
import sys
import types
import unittest

import pymysql

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT not in sys.path:
	sys.path.insert(0, ROOT)

DB_NAME = "catalog_field_filter_tests"
SOCKET = "/var/run/mysqld/mysqld.sock"

# frappe/model/__init__.py default_fields and optional_fields at ed69bc0.
DEFAULT_FIELDS = (
	"doctype", "name", "owner", "creation", "modified", "modified_by",
	"parent", "parentfield", "parenttype", "idx", "docstatus",
)
OPTIONAL_FIELDS = ("_user_tags", "_comments", "_assign", "_liked_by", "_seen")
NUMERIC_FIELDTYPES = ("Check", "Float", "Int", "Currency", "Percent")

PUBLISHED = ("PUB-MATCH", "PUB-OTHER", "PUB-PHONE")
COST_MATCHES = ("PUB-MATCH", "PUB-PHONE")


class _dict(dict):
	def __getattr__(self, key):
		ret = self.get(key)
		if not ret and key.startswith("__"):
			raise AttributeError()
		return ret

	def __setattr__(self, key, value):
		self[key] = value


class PageContext(object):
	"""Website context. A dict cannot hold "items" because that name is a method."""

	def update(self, values):
		for key, value in values.items():
			setattr(self, key, value)


class DocField(object):
	def __init__(self, fieldname, fieldtype, options=None):
		self.fieldname = fieldname
		self.fieldtype = fieldtype
		self.options = options

	def get(self, key, default=None):
		return getattr(self, key, default)


class ItemMeta(object):
	def __init__(self, fields):
		self.fields = fields
		self._by_name = {df.fieldname: df for df in fields}

	def has_field(self, fieldname):
		return fieldname in self._by_name

	def get_field(self, fieldname):
		return self._by_name.get(fieldname)

	def get(self, key, filters=None):
		if key != "fields":
			raise KeyError(key)
		out = []
		for df in self.fields:
			if filters and any(getattr(df, name, None) != expected for name, expected in filters.items()):
				continue
			out.append(df)
		return out

	def get_table_fields(self):
		return [df for df in self.fields if df.fieldtype in ("Table", "Table MultiSelect")]


def _flt(value, precision=None):
	# frappe/utils/data.py flt at ed69bc0
	if isinstance(value, str):
		value = value.replace(",", "")
	try:
		number = float(value)
	except Exception:
		number = 0.0
	return number


def _cint(value):
	try:
		return int(float(value))
	except Exception:
		return 0


def _parse_json(val):
	# frappe/utils/__init__.py parse_json at ed69bc0
	if isinstance(val, str):
		val = json.loads(val)
	if isinstance(val, dict) and not isinstance(val, _dict):
		val = _dict(val)
	return val


def _escape(value, percent=True):
	# frappe/database/mariadb/database.py MariaDBDatabase.escape at ed69bc0.
	# pymysql 1.0 keeps escape_string on pymysql.converters.
	if value is None:
		value = ""
	value = pymysql.converters.escape_string(str(value)).replace("`", "\\`")
	if percent:
		value = value.replace("%", "%%")
	return "'" + value + "'"


def _is_json(text):
	# frappe/utils/html_utils.py is_json at ed69bc0
	try:
		json.loads(text)
	except ValueError:
		return False
	return True


def _load_item_meta():
	path = os.path.join(ROOT, "erpnext", "stock", "doctype", "item", "item.json")
	with open(path) as handle:
		payload = json.load(handle)
	fields = []
	for row in payload["fields"]:
		if row.get("fieldname"):
			fields.append(DocField(row["fieldname"], row.get("fieldtype"), row.get("options")))
	return ItemMeta(fields)


def _sanitize_column(column_name):
	# frappe/utils/data.py sanitize_column at ed69bc0, for names without ifnull.
	import re
	if re.compile("^.*[,'();].*").match(column_name):
		raise ValueError("Invalid field name {0}".format(column_name))


def _get_filter(doctype, raw, meta):
	# frappe/utils/data.py get_filter at ed69bc0, for the operators the catalog emits.
	if isinstance(raw, dict):
		key, value = next(iter(raw.items()))
		raw = [doctype, key, "=", value]
	if not isinstance(raw, (list, tuple)):
		raise ValueError("Filter must be a tuple or list")
	if len(raw) == 3:
		raw = (doctype, raw[0], raw[1], raw[2])
	elif len(raw) > 4:
		raw = raw[0:4]
	elif len(raw) != 4:
		raise ValueError("Filter must have 4 values")
	parsed = _dict(doctype=raw[0], fieldname=raw[1], operator=raw[2], value=raw[3])
	_sanitize_column(parsed.fieldname)
	if not parsed.operator:
		parsed.operator = "="
	valid = ("=", "!=", ">", "<", ">=", "<=", "like", "not like", "in", "not in", "is",
		"between", "descendants of", "ancestors of", "not descendants of", "not ancestors of",
		"timespan", "previous", "next")
	if parsed.operator.lower() not in valid:
		raise ValueError("Operator must be one of {0}".format(", ".join(valid)))
	if parsed.doctype and parsed.fieldname not in DEFAULT_FIELDS + OPTIONAL_FIELDS:
		if not meta.has_field(parsed.fieldname):
			for df in meta.get_table_fields():
				child = meta
				if child.has_field(parsed.fieldname):
					parsed.doctype = df.options
					break
	df = meta.get_field(parsed.fieldname)
	parsed.fieldtype = df.fieldtype if df else None
	return parsed


class DatabaseQuery(object):
	"""The filter-condition portion of frappe.model.db_query.DatabaseQuery at ed69bc0.

	get_all sets ignore_permissions and then this builder turns each filter into SQL.
	Catalog code never selects valuation_rate; the condition is what makes a guess
	observable. Conditions are executed on MariaDB, not reimplemented in Python.
	"""

	def __init__(self, doctype, user=None):
		self.doctype = doctype
		self.tables = []
		self.flags = _dict()
		self.ignore_ifnull = False
		self.user = user

	def append_table(self, table_name):
		self.tables.append(table_name)

	def build_filter_conditions(self, filters, conditions, ignore_permissions=None):
		if ignore_permissions is not None:
			self.flags.ignore_permissions = ignore_permissions
		if isinstance(filters, dict):
			filters = [filters]
		for raw in filters or []:
			conditions.append(self.prepare_filter_condition(raw))

	def prepare_filter_condition(self, raw):
		meta = frappe.get_meta(self.doctype)
		parsed = _get_filter(self.doctype, raw, meta)
		tname = "`tab" + parsed.doctype + "`"
		if tname not in self.tables:
			self.append_table(tname)
		column_name = "{tname}.{fname}".format(tname=tname, fname=parsed.fieldname)
		can_be_null = True
		operator = parsed.operator
		if operator.lower() in ("in", "not in"):
			values = parsed.value or ""
			if isinstance(values, str):
				values = values.split(",")
			escaped = [_escape((value or "").strip(), percent=False) for value in values]
			value = "({0})".format(", ".join(escaped)) if escaped else "('')"
			fallback = "''"
		else:
			df = meta.get("fields", {"fieldname": parsed.fieldname})
			df = df[0] if df else None
			if df and df.fieldtype in NUMERIC_FIELDTYPES:
				can_be_null = False
			# String values for non-numeric columns stay quoted. Numeric columns use flt.
			# frappe/model/db_query.py prepare_filter_condition at ed69bc0.
			if isinstance(parsed.value, str) and (not df or df.fieldtype not in NUMERIC_FIELDTYPES):
				value = "" if parsed.value is None else parsed.value
				fallback = "''"
			elif operator == "=" and df and df.fieldtype in ("Link", "Data"):
				value = parsed.value or "''"
				fallback = "''"
			else:
				value = _flt(parsed.value)
				fallback = 0
			if isinstance(value, str) and operator.lower() != "between":
				value = _escape(value, percent=False)
		if (self.ignore_ifnull or not can_be_null
			or (parsed.value and operator.lower() in ("=", "like"))
			or "ifnull(" in column_name.lower()):
			condition = "{column_name} {operator} {value}".format(
				column_name=column_name, operator=operator, value=value)
		else:
			condition = "ifnull({column_name}, {fallback}) {operator} {value}".format(
				column_name=column_name, fallback=fallback, operator=operator, value=value)
		return condition


def _connect(database=None):
	return pymysql.connect(
		unix_socket=SOCKET,
		user="root",
		database=database,
		autocommit=True,
	)


def _ensure_database():
	conn = _connect()
	try:
		with conn.cursor() as cursor:
			cursor.execute("CREATE DATABASE IF NOT EXISTS `{0}`".format(DB_NAME))
	finally:
		conn.close()


class CatalogDatabase(object):
	def __init__(self):
		_ensure_database()
		self.conn = _connect(DB_NAME)
		self.last_sql = None
		self.statements = []
		self._create_table()

	def close(self):
		self.conn.close()

	def _create_table(self):
		with self.conn.cursor() as cursor:
			cursor.execute("DROP TABLE IF EXISTS `tabItem`")
			cursor.execute(
				"""
				CREATE TABLE `tabItem` (
					name varchar(140),
					item_code varchar(140),
					item_name varchar(140),
					item_group varchar(140),
					route text,
					description text,
					web_long_description longtext,
					website_image text,
					image text,
					variant_of varchar(140),
					has_variants int(1),
					disabled int(1),
					show_in_website int(1),
					show_variant_in_website int(1),
					weightage int(11),
					valuation_rate decimal(18,6),
					last_purchase_rate decimal(18,6),
					standard_rate decimal(18,6),
					safety_stock decimal(18,6)
				)
				"""
			)

	def reset_items(self):
		rows = [
			("PUB-MATCH", "PUB-MATCH", "Published Match", "Laptops", 1, 0, 0, "42.500000", "17.250000", "80.000000", "9.000000"),
			("PUB-OTHER", "PUB-OTHER", "Published Other", "Laptops", 1, 0, 0, "99.000000", "3.000000", "10.000000", "1.000000"),
			("PUB-PHONE", "PUB-PHONE", "Published Phone", "Phones", 1, 0, 0, "42.500000", "1.000000", "40.000000", "4.000000"),
			("HIDDEN", "HIDDEN", "Unpublished", "Laptops", 0, 0, 0, "42.500000", "17.250000", "80.000000", "9.000000"),
		]
		with self.conn.cursor() as cursor:
			cursor.execute("DELETE FROM `tabItem`")
			cursor.executemany(
				"""
				INSERT INTO `tabItem`
					(name, item_code, item_name, item_group, show_in_website,
					 show_variant_in_website, disabled, valuation_rate,
					 last_purchase_rate, standard_rate, safety_stock)
				VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
				""",
				rows,
			)

	def sql(self, query, *args, **kwargs):
		self.statements.append(query)
		self.last_sql = query
		as_dict = kwargs.get("as_dict")
		with self.conn.cursor() as cursor:
			cursor.execute(query)
			if cursor.description is None:
				return []
			columns = [col[0] for col in cursor.description]
			fetched = cursor.fetchall()
		if as_dict:
			return [_dict(zip(columns, row)) for row in fetched]
		return fetched

	def escape(self, value, percent=True):
		return _escape(value, percent=percent)

	def count(self, *args, **kwargs):
		return 0

	def get_single_value(self, doctype, fieldname, cache=False):
		# frappe/database/database.py get_single_value reads the Single value.
		# Tests keep that value on the in-memory Products Settings doc.
		doc = frappe.docs.get(doctype) or _dict()
		return doc.get(fieldname)


def _install_stubs(item_meta, database):
	frappe = types.ModuleType("frappe")
	frappe.__path__ = []
	frappe._dict = _dict
	frappe.whitelist = _whitelist
	frappe.parse_json = _parse_json
	frappe._ = lambda message, *args, **kwargs: message
	frappe.guest_methods = []
	frappe.session = _dict(user="Guest")
	frappe.local = _dict(form_dict=_dict(), session=frappe.session)
	frappe.form_dict = frappe.local.form_dict
	frappe.get_meta = lambda doctype: item_meta if doctype == "Item" else ItemMeta([])
	frappe.db = database
	frappe.docs = {}

	def get_doc(doctype, name=None):
		if name is None:
			return frappe.docs[doctype]
		return frappe.docs[(doctype, name)]

	frappe.get_doc = get_doc
	frappe.get_cached_doc = get_doc

	def get_all(doctype, *args, **kwargs):
		# frappe/__init__.py get_all at ed69bc0: permissions are not checked.
		kwargs["ignore_permissions"] = True
		return get_list(doctype, *args, **kwargs)

	def get_list(doctype, fields=None, filters=None, or_filters=None, start=0, limit=None,
		pluck=None, distinct=None, **kwargs):
		query = DatabaseQuery(doctype)
		query.flags.ignore_permissions = True
		conditions = []
		or_conditions = []
		query.build_filter_conditions(filters or [], conditions)
		query.build_filter_conditions(or_filters or [], or_conditions)
		parts = []
		if conditions:
			parts.append(" and ".join(conditions))
		if or_conditions:
			parts.append("(" + " or ".join(or_conditions) + ")")
		where = (" where " + " and ".join(parts)) if parts else ""
		if pluck:
			selected = "`tab{0}`.`{1}`".format(doctype, pluck)
		else:
			columns = fields or ["name"]
			selected = ", ".join("`tab{0}`.`{1}`".format(doctype, column) for column in columns)
		limit_sql = ""
		if limit:
			limit_sql = " limit {0} offset {1}".format(int(limit), int(start or 0))
		rows = database.sql("select {0} from `tab{1}`{2}{3}".format(selected, doctype, where, limit_sql), as_dict=not pluck)
		if pluck:
			return [row[0] for row in rows]
		return rows

	frappe.get_all = get_all
	frappe.get_list = get_list

	def render_template(path, context):
		if "not_found" in path:
			return "NOT_FOUND"
		item = context.get("item")
		return "ITEM:{0}".format(item.item_code)

	frappe.render_template = render_template
	sys.modules["frappe"] = frappe

	utils = types.ModuleType("frappe.utils")
	utils.__path__ = []
	utils.cint = _cint
	utils.cstr = lambda value: "" if value is None else str(value)
	utils.nowdate = lambda: "2021-02-12"
	utils.parse_json = _parse_json
	utils.getdate = lambda value=None: value
	sys.modules["frappe.utils"] = utils
	frappe.utils = utils

	nested = types.ModuleType("frappe.utils.nestedset")
	nested.NestedSet = type("NestedSet", (), {})
	sys.modules["frappe.utils.nestedset"] = nested

	website = types.ModuleType("frappe.website")
	website.__path__ = []
	sys.modules["frappe.website"] = website
	generator = types.ModuleType("frappe.website.website_generator")
	generator.WebsiteGenerator = type("WebsiteGenerator", (), {})
	sys.modules["frappe.website.website_generator"] = generator
	render = types.ModuleType("frappe.website.render")
	render.clear_cache = lambda *args, **kwargs: None
	sys.modules["frappe.website.render"] = render
	doctype_mod = types.ModuleType("frappe.website.doctype")
	doctype_mod.__path__ = []
	sys.modules["frappe.website.doctype"] = doctype_mod
	slideshow_pkg = types.ModuleType("frappe.website.doctype.website_slideshow")
	slideshow_pkg.__path__ = []
	sys.modules["frappe.website.doctype.website_slideshow"] = slideshow_pkg
	slideshow = types.ModuleType("frappe.website.doctype.website_slideshow.website_slideshow")
	slideshow.get_slideshow = lambda *args, **kwargs: None
	sys.modules["frappe.website.doctype.website_slideshow.website_slideshow"] = slideshow

	model = types.ModuleType("frappe.model")
	model.__path__ = []
	sys.modules["frappe.model"] = model
	db_query = types.ModuleType("frappe.model.db_query")
	db_query.DatabaseQuery = DatabaseQuery
	sys.modules["frappe.model.db_query"] = db_query

	product_info = types.ModuleType("erpnext.shopping_cart.product_info")
	product_info.get_product_info_for_website = lambda *args, **kwargs: _dict()
	product_info.set_product_info_for_website = lambda *args, **kwargs: None
	sys.modules["erpnext.shopping_cart.product_info"] = product_info

	utilities = types.ModuleType("erpnext.utilities")
	utilities.__path__ = []
	sys.modules["erpnext.utilities"] = utilities
	product_util = types.ModuleType("erpnext.utilities.product")
	product_util.get_qty_in_stock = lambda *args, **kwargs: _dict()
	sys.modules["erpnext.utilities.product"] = product_util

	cache = types.ModuleType("erpnext.portal.product_configurator.item_variants_cache")
	cache.ItemVariantsCacheManager = type("ItemVariantsCacheManager", (), {"__init__": lambda self, item_code: None})
	sys.modules["erpnext.portal.product_configurator.item_variants_cache"] = cache

	six = types.ModuleType("six")
	six.__path__ = []
	moves = types.ModuleType("six.moves")
	moves.__path__ = []
	urllib_mod = types.ModuleType("six.moves.urllib")
	urllib_mod.__path__ = []
	parse_mod = types.ModuleType("six.moves.urllib.parse")
	parse_mod.quote = lambda value, *args, **kwargs: value
	urllib_mod.parse = parse_mod
	moves.urllib = urllib_mod
	six.moves = moves
	sys.modules["six"] = six
	sys.modules["six.moves"] = moves
	sys.modules["six.moves.urllib"] = urllib_mod
	sys.modules["six.moves.urllib.parse"] = parse_mod
	return frappe


def _whitelist(allow_guest=False, xss_safe=False, methods=None):
	def inner(fn):
		fn.allow_guest = allow_guest
		if allow_guest:
			frappe.guest_methods.append(fn)
		return fn
	return inner


def _call_as_guest(method, **kwargs):
	# frappe/handler.py is_whitelisted at ed69bc0. JSON arguments are not rewritten.
	if method not in frappe.guest_methods:
		raise PermissionError("Not permitted")
	for key, value in kwargs.items():
		if isinstance(value, str) and not _is_json(value):
			raise AssertionError("guest string {0} would be HTML-sanitized".format(key))
	return method(**kwargs)


def _apply_guest_query(args):
	# frappe/app.py make_form_dict at ed69bc0 copies request.args into form_dict.
	# frappe/auth.py LoginManager leaves an anonymous request as Guest.
	frappe.local.form_dict = _dict({
		key: value[0] if isinstance(value, (list, tuple)) else value
		for key, value in args.items()
	})
	frappe.form_dict = frappe.local.form_dict
	frappe.session.user = "Guest"


def _codes(items):
	return sorted(item.item_code for item in items)


frappe = None
all_products = None
item_group_module = None
catalog_utils = None
database = None


def setUpModule():
	global frappe, all_products, item_group_module, catalog_utils, database
	item_meta = _load_item_meta()
	database = CatalogDatabase()
	frappe = _install_stubs(item_meta, database)
	import erpnext.shopping_cart.product_query  # noqa: F401
	import erpnext.shopping_cart.filters  # noqa: F401
	import erpnext.portal.product_configurator.utils as catalog_utils
	# The page lives in www/all-products. importlib loads that directory name.
	import importlib
	all_products = importlib.import_module("erpnext.www.all-products.index")
	import erpnext.setup.doctype.item_group.item_group as item_group_module


def tearDownModule():
	if database is not None:
		database.close()


class TestUnrestrictedCatalogFieldFilters(unittest.TestCase):
	def setUp(self):
		database.reset_items()
		database.statements = []
		# Products Settings lists only item_group. validate_field_filters rejects
		# Currency and Float, so valuation_rate cannot be configured as a catalog filter.
		frappe.docs["Products Settings"] = _dict(
			products_per_page=None,
			hide_variants=0,
			enable_field_filters=1,
			filter_fields=[_dict(fieldname="item_group")],
			filter_attributes=[],
		)
		frappe.docs["Shopping Cart Settings"] = _dict()
		frappe.session.user = "Guest"

	def test_query_engine_matches_scalar_cost_on_mariadb(self):
		rows = frappe.get_all(
			"Item",
			fields=["item_code"],
			filters=[["valuation_rate", "=", "42.5"]],
			or_filters=[["show_in_website", "=", 1]],
		)
		self.assertEqual(_codes(rows), sorted(COST_MATCHES))
		self.assertIn("`tabItem`.valuation_rate = 42.5", database.last_sql)

	def test_query_engine_matches_canonical_decimal_list_on_mariadb(self):
		rows = frappe.get_all(
			"Item",
			fields=["item_code"],
			filters=[["valuation_rate", "IN", ["42.500000"]]],
			or_filters=[["show_in_website", "=", 1]],
		)
		self.assertEqual(_codes(rows), sorted(COST_MATCHES))
		self.assertIn("IN ('42.500000')", database.last_sql)

	def test_all_products_scalar_valuation_rate_does_not_identify_a_product(self):
		items = self._all_products({"valuation_rate": "42.5"})
		self.assertEqual(_codes(items), sorted(PUBLISHED))
		self.assertNotIn("HIDDEN", _codes(items))
		self._assert_product_query_omits("valuation_rate")

	def test_all_products_scalar_last_purchase_rate_does_not_identify_a_product(self):
		items = self._all_products({"last_purchase_rate": "17.25"})
		self.assertEqual(_codes(items), sorted(PUBLISHED))
		self._assert_product_query_omits("last_purchase_rate")

	def test_all_products_scalar_safety_stock_does_not_identify_a_product(self):
		items = self._all_products({"safety_stock": "9"})
		self.assertEqual(_codes(items), sorted(PUBLISHED))
		self._assert_product_query_omits("safety_stock")

	def test_all_products_decimal_list_does_not_identify_a_product(self):
		# A list becomes IN. decimal(18,6) matches the stored scale, not a shorter guess.
		items = self._all_products({"valuation_rate": ["42.500000", "1.000000"]})
		self.assertEqual(_codes(items), sorted(PUBLISHED))
		self._assert_product_query_omits("valuation_rate")

	def test_configured_item_group_filter_still_limits_the_catalog(self):
		items = self._all_products({"item_group": ["Laptops"]})
		self.assertEqual(_codes(items), ["PUB-MATCH", "PUB-OTHER"])

	def test_item_group_page_keeps_its_group_and_ignores_cost(self):
		frappe.docs[("Item Group", "Laptops")] = _dict(
			name="Laptops",
			filter_fields=[_dict(fieldname="item_group")],
			filter_attributes=[],
		)
		_apply_guest_query({
			"field_filters": json.dumps({
				"valuation_rate": "42.5",
				"item_group": ["Phones"],
			})
		})
		context = PageContext()
		group = _dict(name="Laptops", parent_item_group=None, slideshow=None, website_title=None)
		item_group_module.ItemGroup.get_context(group, context)
		self.assertEqual(_codes(context.items), ["PUB-MATCH", "PUB-OTHER"])
		self._assert_product_query_omits("valuation_rate")
		product_sql = "\n".join(self._product_queries())
		self.assertIn("item_group", product_sql)

	def test_guest_website_method_ignores_one_value_cost_list(self):
		# get_items_by_fields uses "=" for a one-element list, then a guest-whitelisted
		# method returns only the rows that matched.
		self.assertTrue(catalog_utils.get_products_html_for_website.allow_guest)
		html = _call_as_guest(
			catalog_utils.get_products_html_for_website,
			field_filters=json.dumps({"valuation_rate": ["42.5"]}),
		)
		for code in PUBLISHED:
			self.assertIn("ITEM:{0}".format(code), html)
		self.assertNotIn("ITEM:HIDDEN", html)
		self._assert_product_query_omits("valuation_rate")

	def test_guest_website_method_ignores_last_purchase_rate_list(self):
		html = _call_as_guest(
			catalog_utils.get_products_html_for_website,
			field_filters=json.dumps({"last_purchase_rate": ["17.25"]}),
		)
		for code in PUBLISHED:
			self.assertIn("ITEM:{0}".format(code), html)
		self._assert_product_query_omits("last_purchase_rate")

	def _product_queries(self):
		return [
			statement for statement in database.statements
			if "item_code" in statement or "web_long_description" in statement
		]

	def _assert_product_query_omits(self, column):
		queries = self._product_queries()
		self.assertTrue(queries, "catalog query did not run")
		for statement in queries:
			self.assertNotIn(column, statement, statement)

	def _all_products(self, field_filters):
		_apply_guest_query({"field_filters": json.dumps(field_filters)})
		self.assertEqual(frappe.session.user, "Guest")
		context = PageContext()
		all_products.get_context(context)
		return context.items


if __name__ == "__main__":
	unittest.main()
