# -*- coding: utf-8 -*-
# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from __future__ import unicode_literals
from html import escape

import frappe
from frappe.model.document import Document
from frappe import _

class ChequePrintTemplate(Document):
	pass

def get_message_as_text(message):
	# The message is placed into Jinja source, so braces must not reach the template as delimiters.
	return escape(message, quote=True).replace("{", "&#123;").replace("}", "&#125;")

def get_position(value):
	return float(value or 0)

@frappe.whitelist()
def create_or_update_cheque_print_format(template_name):
	if not frappe.db.exists("Print Format", template_name):
		cheque_print = frappe.new_doc("Print Format")
		cheque_print.check_permission("create")
		cheque_print.update({
			"doc_type": "Payment Entry",
			"standard": "No",
			"custom_format": 1,
			"print_format_type": "Jinja",
			"name": template_name
		})
	else:
		cheque_print = frappe.get_doc("Print Format", template_name)
		cheque_print.check_permission("write")

	doc = frappe.get_doc("Cheque Print Template", template_name)

	cheque_print.html = """
<style>
	.print-format {
		padding: 0px;
	}
	@media screen {
		.print-format {
			padding: 0in;
		}
	}
</style>
<div style="position: relative; top:%(starting_position_from_top_edge)scm">
	<div style="width:%(cheque_width)scm;height:%(cheque_height)scm;">
		<span style="top:%(acc_pay_dist_from_top_edge)scm; left:%(acc_pay_dist_from_left_edge)scm;
			border-bottom: solid 1px;border-top:solid 1px; width:2cm;text-align: center; position: absolute;">
				%(message_to_show)s
		</span>
		<span style="top:%(date_dist_from_top_edge)scm; left:%(date_dist_from_left_edge)scm;
			position: absolute;">
			{{ frappe.utils.formatdate(doc.reference_date) or '' }}
		</span>
		<span style="top:%(acc_no_dist_from_top_edge)scm;left:%(acc_no_dist_from_left_edge)scm;
			position: absolute;  min-width: 6cm;">
			{{ doc.account_no or '' }}
		</span>
		<span style="top:%(payer_name_from_top_edge)scm;left: %(payer_name_from_left_edge)scm;
			position: absolute;  min-width: 6cm;">
			{{doc.party_name}}
		</span>
		<span style="top:%(amt_in_words_from_top_edge)scm; left:%(amt_in_words_from_left_edge)scm;
			position: absolute; display: block; width: %(amt_in_word_width)scm;
			line-height:%(amt_in_words_line_spacing)scm; word-wrap: break-word;">
				{{frappe.utils.money_in_words(doc.base_paid_amount or doc.base_received_amount)}}
		</span>
		<span style="top:%(amt_in_figures_from_top_edge)scm;left: %(amt_in_figures_from_left_edge)scm;
			position: absolute; min-width: 4cm;">
			{{doc.get_formatted("base_paid_amount") or doc.get_formatted("base_received_amount")}}
		</span>
		<span style="top:%(signatory_from_top_edge)scm;left: %(signatory_from_left_edge)scm;
			position: absolute;  min-width: 6cm;">
			{{doc.company}}
		</span>
	</div>
</div>"""%dict({
		fieldname: get_position(doc.get(fieldname)) for fieldname in (
			"cheque_width", "cheque_height",
			"acc_pay_dist_from_top_edge", "acc_pay_dist_from_left_edge",
			"date_dist_from_top_edge", "date_dist_from_left_edge",
			"acc_no_dist_from_top_edge", "acc_no_dist_from_left_edge",
			"payer_name_from_top_edge", "payer_name_from_left_edge",
			"amt_in_words_from_top_edge", "amt_in_words_from_left_edge",
			"amt_in_word_width", "amt_in_words_line_spacing",
			"amt_in_figures_from_top_edge", "amt_in_figures_from_left_edge",
			"signatory_from_top_edge", "signatory_from_left_edge"
		)
	},
		starting_position_from_top_edge=get_position(doc.starting_position_from_top_edge) \
			if doc.cheque_size == "A4" else 0.0,
		message_to_show=get_message_as_text(doc.message_to_show or _("Account Pay Only"))
	)

	cheque_print.save()

	frappe.db.set_value("Cheque Print Template", template_name, "has_print_format", 1)

	return cheque_print
