# -*- coding: utf-8 -*-
# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from __future__ import unicode_literals

import json
import os
import importlib.util
import unittest

import frappe
import erpnext
from erpnext.portal.product_configurator.utils import get_products_html_for_website
from erpnext.shopping_cart.product_query import ProductQuery
from erpnext.stock.doctype.item.test_item import make_item

test_dependencies = ["Item"]

# Rates that are not used by the standard Item fixtures. A published product
# page does not render these columns; guessing one of them must not change
# which product cards come back.
VALUATION_A = 880001
VALUATION_B = 880002
LAST_PURCHASE_A = 515151
LAST_PURCHASE_B = 515152


class TestUnrestrictedItemColumnFilters(unittest.TestCase):
	def setUp(self):
		self.item_a = self._publish_item(
			"_Test Cost Oracle A", VALUATION_A, LAST_PURCHASE_A
		)
		self.item_b = self._publish_item(
			"_Test Cost Oracle B", VALUATION_B, LAST_PURCHASE_B
		)
		self._configure_filters(enabled=1)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.form_dict = frappe._dict()
		frappe.db.rollback()

	def test_guest_html_search_does_not_reveal_valuation_rate(self):
		self.assertIn(get_products_html_for_website, frappe.guest_methods)
		frappe.set_user("Guest")
		self.assertEqual(
			self._html_outcome({"valuation_rate": [VALUATION_A]}),
			self._html_outcome({"valuation_rate": [VALUATION_B]}),
		)

	def test_guest_html_search_does_not_reveal_last_purchase_rate(self):
		frappe.set_user("Guest")
		self.assertEqual(
			self._html_outcome({"last_purchase_rate": [LAST_PURCHASE_A]}),
			self._html_outcome({"last_purchase_rate": [LAST_PURCHASE_B]}),
		)

	def test_guest_html_search_does_not_reveal_cost_when_filters_are_disabled(self):
		self._configure_filters(enabled=0)
		frappe.set_user("Guest")
		self.assertEqual(
			self._html_outcome({"valuation_rate": [VALUATION_A]}),
			self._html_outcome({"valuation_rate": [VALUATION_B]}),
		)

	def test_guest_html_search_does_not_apply_cost_beside_an_allowed_field(self):
		"""A configured item_group filter must not keep a cost column in the same request."""
		frappe.set_user("Guest")
		group = self.item_a.item_group
		self.assertEqual(
			self._html_outcome({
				"item_group": [group],
				"valuation_rate": [VALUATION_A],
			}),
			self._html_outcome({
				"item_group": [group],
				"valuation_rate": [VALUATION_B],
			}),
		)

	def test_guest_html_search_string_candidates_are_not_an_oracle(self):
		"""Several guessed amounts are sent as strings, which is how a multi-value filter is built."""
		frappe.set_user("Guest")
		self.assertEqual(
			self._html_outcome({"valuation_rate": [str(VALUATION_A), "1"]}),
			self._html_outcome({"valuation_rate": [str(VALUATION_B), "2"]}),
		)
		self.assertEqual(
			self._html_outcome({"last_purchase_rate": [str(LAST_PURCHASE_A), "1"]}),
			self._html_outcome({"last_purchase_rate": [str(LAST_PURCHASE_B), "2"]}),
		)

	def test_product_query_does_not_reveal_valuation_rate(self):
		frappe.set_user("Guest")
		self.assertEqual(
			self._query_outcome({"valuation_rate": VALUATION_A}),
			self._query_outcome({"valuation_rate": VALUATION_B}),
		)
		self.assertEqual(
			self._query_outcome({"last_purchase_rate": LAST_PURCHASE_A}),
			self._query_outcome({"last_purchase_rate": LAST_PURCHASE_B}),
		)

	def test_all_products_page_does_not_reveal_valuation_rate(self):
		page = self._all_products_module()
		frappe.set_user("Guest")
		self.assertEqual(
			self._page_outcome(page.get_context, {"valuation_rate": VALUATION_A}),
			self._page_outcome(page.get_context, {"valuation_rate": VALUATION_B}),
		)
		self.assertEqual(
			self._page_outcome(page.get_context, {"last_purchase_rate": LAST_PURCHASE_A}),
			self._page_outcome(page.get_context, {"last_purchase_rate": LAST_PURCHASE_B}),
		)

	def test_item_group_page_does_not_reveal_cost_columns(self):
		group = frappe.get_doc("Item Group", self.item_a.item_group)
		if not group.show_in_website:
			group.show_in_website = 1
			group.save()
		frappe.set_user("Guest")
		self.assertEqual(
			self._group_outcome(group, {"valuation_rate": VALUATION_A}),
			self._group_outcome(group, {"valuation_rate": VALUATION_B}),
		)
		self.assertEqual(
			self._group_outcome(group, {"last_purchase_rate": LAST_PURCHASE_A}),
			self._group_outcome(group, {"last_purchase_rate": LAST_PURCHASE_B}),
		)

	def test_attribute_and_field_filters_do_not_reveal_valuation_rate(self):
		"""The attribute intersection still queries Item columns through the same field filters."""
		self._publish_variant("_Test Cost Oracle Variant", VALUATION_A, LAST_PURCHASE_A)
		frappe.set_user("Guest")
		attributes = {"Test Size": ["Medium"]}
		self.assertEqual(
			self._html_outcome({"valuation_rate": [VALUATION_A]}, attributes),
			self._html_outcome({"valuation_rate": [VALUATION_B]}, attributes),
		)

	def _publish_item(self, item_code, valuation_rate, last_purchase_rate):
		item = make_item(item_code, {
			"is_stock_item": 0,
			"stock_uom": "_Test UOM",
			"item_group": "_Test Item Group",
			"show_in_website": 1,
			"valuation_rate": valuation_rate,
			"last_purchase_rate": last_purchase_rate,
		})
		# make_item returns an existing row without applying properties.
		item.show_in_website = 1
		item.disabled = 0
		item.valuation_rate = valuation_rate
		item.last_purchase_rate = last_purchase_rate
		item.save()
		return item

	def _publish_variant(self, item_code, valuation_rate, last_purchase_rate):
		if not frappe.db.exists("Item", item_code):
			frappe.get_doc({
				"doctype": "Item",
				"item_code": item_code,
				"item_name": item_code,
				"description": item_code,
				"is_stock_item": 0,
				"stock_uom": "_Test UOM",
				"variant_of": "_Test Variant Item",
				"item_group": "_Test Item Group",
				"show_variant_in_website": 1,
				"valuation_rate": valuation_rate,
				"last_purchase_rate": last_purchase_rate,
				"attributes": [{
					"attribute": "Test Size",
					"attribute_value": "Medium",
				}],
			}).insert()
		else:
			frappe.db.set_value("Item", item_code, {
				"show_variant_in_website": 1,
				"disabled": 0,
				"valuation_rate": valuation_rate,
				"last_purchase_rate": last_purchase_rate,
			})

	def _configure_filters(self, enabled):
		frappe.set_user("Administrator")
		settings = frappe.get_doc("Products Settings")
		settings.enable_field_filters = enabled
		settings.hide_variants = 0
		settings.filter_fields = []
		if enabled:
			settings.append("filter_fields", {"fieldname": "item_group"})
		settings.save()
		frappe.clear_cache()

	def _html_outcome(self, field_filters, attribute_filters=None):
		def call():
			return get_products_html_for_website(
				field_filters=json.dumps(field_filters),
				attribute_filters=json.dumps(attribute_filters) if attribute_filters else None,
			)
		return self._outcome(call)

	def _query_outcome(self, field_filters):
		def call():
			return ProductQuery().query(fields=field_filters)
		return self._outcome(call)

	def _page_outcome(self, get_context, field_filters):
		def call():
			frappe.form_dict = frappe._dict({
				"field_filters": json.dumps(field_filters),
			})
			context = frappe._dict()
			get_context(context)
			return context.get("items")
		return self._outcome(call)

	def _group_outcome(self, group, field_filters):
		def call():
			# The group page reads the same request keys as all-products, then
			# forces item_group. Other caller-supplied columns stay in the dict.
			frappe.form_dict = frappe._dict({
				"field_filters": json.dumps(field_filters),
			})
			context = frappe._dict()
			group.get_context(context)
			return context.get("items")
		return self._outcome(call)

	def _outcome(self, call):
		try:
			value = call()
		except Exception as exc:
			return ("error", exc.__class__.__name__)
		if isinstance(value, str):
			return ("html", " ".join(value.split()))
		names = []
		for row in value or []:
			names.append(row.get("name") if isinstance(row, dict) else row)
		return ("rows", tuple(sorted(names)))

	def _all_products_module(self):
		path = os.path.join(os.path.dirname(erpnext.__file__), "www", "all-products", "index.py")
		spec = importlib.util.spec_from_file_location("all_products_index_under_test", path)
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		return module
