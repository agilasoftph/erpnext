# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from __future__ import unicode_literals

import unittest

import frappe
from frappe.utils import flt

from erpnext.shopping_cart.cart import (
	_get_cart_quotation,
	add_new_address,
	get_party,
	place_order,
	request_for_quotation,
	update_cart,
	update_cart_address,
)
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

WAREHOUSE = "_Test Warehouse - _TC"
COMPANY = "_Test Company"
PRICE_LIST = "_Test Price List India"

test_dependencies = [
	"Company",
	"Item",
	"Item Group",
	"Warehouse",
	"UOM",
	"Price List",
	"Customer Group",
	"Customer",
	"Contact",
	"Address",
]


class TestZeroPriceSalesOrder(unittest.TestCase):
	"""Shopping-cart checkout must not submit a zero-rate sales order.

	These tests fail while a website user can add a sales item that has no
	selling price (including an item that is not published on the website)
	and place an order. They pass once cart update and place order reject
	that input before any quotation line or sales order is saved.
	"""

	def setUp(self):
		frappe.set_user("Administrator")
		self.enable_shopping_cart()
		frappe.db.set_value("Selling Settings", "Selling Settings", "validate_selling_price", 0)
		self.ensure_fiscal_year()
		self.users = []

	def tearDown(self):
		frappe.set_user("Administrator")
		self.disable_shopping_cart()

	def test_unpublished_nonstock_item_without_price_cannot_become_sales_order(self):
		item_code = "_Test Zero Rate Service"
		self.make_sales_item(item_code, is_stock_item=0, show_in_website=0)
		self.assert_checkout_rejects(item_code)

	def test_unpublished_stock_item_without_price_cannot_reserve_stock(self):
		item_code = "_Test Zero Rate Stock Item"
		self.make_sales_item(
			item_code,
			is_stock_item=1,
			show_in_website=0,
			website_warehouse=WAREHOUSE,
			item_defaults=[{
				"company": COMPANY,
				"default_warehouse": WAREHOUSE,
			}],
		)
		available = flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": WAREHOUSE}, "actual_qty"))
		if available < 5:
			make_stock_entry(item_code=item_code, qty=5, to_warehouse=WAREHOUSE, rate=25)
			available = flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": WAREHOUSE}, "actual_qty"))
		self.assertGreaterEqual(available, 5)
		reserved_before = self.reserved_qty(item_code)
		self.assert_checkout_rejects(item_code)
		self.assertEqual(self.reserved_qty(item_code), reserved_before)

	def test_published_item_without_price_cannot_become_sales_order(self):
		item_code = "_Test Published Zero Rate Item"
		self.make_sales_item(item_code, is_stock_item=0, show_in_website=1)
		self.assert_checkout_rejects(item_code)

	def test_unpublished_priced_item_cannot_become_sales_order(self):
		item_code = "_Test Unlisted Priced Item"
		self.make_sales_item(item_code, is_stock_item=0, show_in_website=0)
		self.make_item_price(item_code, 15)
		self.assert_checkout_rejects(item_code)

	def test_request_for_quotation_does_not_submit_zero_rate_cart(self):
		item_code = "_Test Zero Rate RFQ Item"
		self.make_sales_item(item_code, is_stock_item=0, show_in_website=0)
		user = self.login_as_new_website_user("zero-rate-rfq@example.com")
		self.attempt(lambda: update_cart(item_code, 1))
		self.attempt(request_for_quotation)

		self.assertFalse(self.quotation_items(item_code))
		self.assertFalse(self.submitted_sales_orders(item_code))
		self.assertFalse(
			frappe.db.sql(
				"""select q.name from `tabQuotation` q
				inner join `tabQuotation Item` qi on qi.parent = q.name
				where qi.item_code = %s and q.docstatus = 1 and q.contact_email = %s""",
				(item_code, user),
			)
		)

	def test_priced_published_item_places_order(self):
		item_code = "_Test Priced Website Item"
		self.make_sales_item(item_code, is_stock_item=0, show_in_website=1)
		self.make_item_price(item_code, 12)
		user = self.login_as_new_website_user("priced-cart-user@example.com")
		self.attach_billing_address()
		update_cart(item_code, 2)
		sales_order_name = place_order()

		sales_order = frappe.get_doc("Sales Order", sales_order_name)
		self.assertEqual(sales_order.docstatus, 1)
		self.assertEqual(sales_order.contact_email, user)
		line = sales_order.get("items", {"item_code": item_code})[0]
		self.assertEqual(flt(line.rate), 12)
		self.assertEqual(flt(line.qty), 2)
		self.assertGreater(flt(sales_order.grand_total), 0)

	def assert_checkout_rejects(self, item_code):
		"""Run the cart update and place-order calls a website user can make.

		A rejection has to happen before a quotation line is stored and
		before a sales order is submitted. Saving the line and then throwing
		is still a failure.
		"""
		self.login_as_new_website_user()
		self.attach_billing_address()
		self.attempt(lambda: update_cart(item_code, 1))
		self.attempt(lambda: update_cart_address("billing", self.address_name))
		self.attempt(place_order)

		self.assertFalse(
			self.quotation_items(item_code),
			"cart stored {0} before refusing the order".format(item_code),
		)
		self.assertFalse(
			self.submitted_sales_orders(item_code),
			"cart submitted a sales order for {0}".format(item_code),
		)

	def attempt(self, fn):
		try:
			return fn()
		except frappe.ValidationError:
			return None

	def attach_billing_address(self):
		party = get_party()
		address = add_new_address({
			"address_title": party.name,
			"address_type": "Billing",
			"address_line1": "1 Station Road",
			"city": "_Test City",
			"country": "India",
			"links": [{
				"link_doctype": party.doctype,
				"link_name": party.name,
			}],
		})
		self.address_name = address.name
		return address

	def login_as_new_website_user(self, email=None):
		email = email or "zero-rate-cart-{0}@example.com".format(frappe.generate_hash(length=6))
		frappe.set_user("Administrator")
		if not frappe.db.exists("User", email):
			user = frappe.get_doc({
				"doctype": "User",
				"user_type": "Website User",
				"email": email,
				"send_welcome_email": 0,
				"first_name": email.split("@")[0],
			})
			user.insert(ignore_permissions=True)
		# Signup assigns Portal Settings.default_role, which is Customer.
		default_role = frappe.db.get_single_value("Portal Settings", "default_role")
		if default_role:
			user_doc = frappe.get_doc("User", email)
			user_doc.add_roles(default_role)
		self.users.append(email)
		frappe.set_user(email)
		# Creating the party is what the cart does for a signed-in website user.
		get_party()
		return email

	def make_sales_item(self, item_code, **properties):
		frappe.set_user("Administrator")
		properties.setdefault("is_sales_item", 1)
		properties.setdefault("is_purchase_item", 0)
		properties.setdefault("stock_uom", "_Test UOM")
		properties.setdefault("valuation_rate", 0)
		properties.setdefault("last_purchase_rate", 0)
		properties.setdefault("standard_rate", 0)
		return make_item(item_code, properties)

	def make_item_price(self, item_code, rate):
		frappe.set_user("Administrator")
		if frappe.db.exists("Item Price", {"item_code": item_code, "price_list": PRICE_LIST}):
			return
		frappe.get_doc({
			"doctype": "Item Price",
			"item_code": item_code,
			"price_list": PRICE_LIST,
			"price_list_rate": rate,
		}).insert(ignore_permissions=True)

	def quotation_items(self, item_code):
		return frappe.db.sql(
			"""select qi.parent, qi.rate, qi.qty, q.docstatus
			from `tabQuotation Item` qi
			inner join `tabQuotation` q on q.name = qi.parent
			where qi.item_code = %s and q.order_type = 'Shopping Cart'""",
			item_code,
			as_dict=1,
		)

	def submitted_sales_orders(self, item_code):
		return frappe.db.sql(
			"""select so.name, soi.rate, soi.qty, soi.warehouse
			from `tabSales Order Item` soi
			inner join `tabSales Order` so on so.name = soi.parent
			where soi.item_code = %s and so.docstatus = 1""",
			item_code,
			as_dict=1,
		)

	def reserved_qty(self, item_code):
		return flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": WAREHOUSE}, "reserved_qty"))

	def ensure_fiscal_year(self):
		from frappe.utils import nowdate, getdate
		today = getdate(nowdate())
		year = str(today.year)
		if frappe.db.exists("Fiscal Year", {"year_start_date": ["<=", today], "year_end_date": [">=", today]}):
			return
		frappe.get_doc({
			"doctype": "Fiscal Year",
			"year": year,
			"year_start_date": "{0}-01-01".format(year),
			"year_end_date": "{0}-12-31".format(year),
		}).insert(ignore_permissions=True)
		frappe.cache().hdel("fiscal_years", COMPANY)

	def enable_shopping_cart(self):
		settings = frappe.get_doc("Shopping Cart Settings", "Shopping Cart Settings")
		settings.update({
			"enabled": 1,
			"enable_checkout": 0,
			"allow_items_not_in_stock": 0,
			"company": COMPANY,
			"default_customer_group": "_Test Customer Group",
			"quotation_series": "_T-Quotation-",
			"price_list": PRICE_LIST,
		})
		settings.save()
		frappe.local.shopping_cart_settings = None

	def disable_shopping_cart(self):
		settings = frappe.get_doc("Shopping Cart Settings", "Shopping Cart Settings")
		settings.enabled = 0
		settings.save()
		frappe.local.shopping_cart_settings = None
		# Drop the open cart so later tests do not reuse a half-built quotation.
		for user in self.users:
			frappe.set_user(user)
			try:
				quotation = _get_cart_quotation()
			except Exception:
				continue
			if quotation and not quotation.get("__islocal") and quotation.docstatus == 0:
				frappe.set_user("Administrator")
				quotation.flags.ignore_permissions = True
				quotation.delete()
