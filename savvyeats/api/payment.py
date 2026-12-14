import frappe
from frappe import _
from frappe.utils import getdate, nowdate, cint, flt
from savvyeats.api.user import send_error_response, send_success_response
import json
from erpnext.accounts.doctype.payment_entry.payment_entry import (
	get_company_defaults,
	get_payment_entry,
)

from savvyeats.api.order import validate_sales_order
from savvyeats.custom.sales_order_savvyeats import sales_order_delivery, validate_addresses


@frappe.whitelist()
def get_payment_link(order_id):
	order = validate_sales_order(order_id)
	if isinstance(order, dict):
		return order

	if order.docstatus != 0:
		message_en = "Order already paid or cancelled."
		message_ar = "تم دفع الطلب بالفعل أو تم إلغاؤه."

		errors = {
			"error": ["Order already paid or cancelled."]
		}
		return send_error_response(message_en, message_ar, errors)
	data = {"url": "/skip-cash/{0}".format(order.name), "payment_status": 0}
	if order.rounded_total == 0:
		data["payment_status"] = 1

	return send_success_response("", "", data)




@frappe.whitelist()
def verify_payment(order_id):
	order = validate_sales_order(order_id)
	if isinstance(order, dict):
		return order

	if order.docstatus != 0:
		message_en = "Order already paid or cancelled."
		message_ar = "تم دفع الطلب بالفعل أو تم إلغاؤه."

		errors = {
			"error": ["Order already paid or cancelled."]
		}
		return send_error_response(message_en, message_ar, errors)

	order = validate_addresses(order)

	def process_order(order):
		if order.customer == "Online Customer":
			customer_data = frappe.get_all("Customer", filters={"user": frappe.session.user}, fields=["name", "customer_name"])
			if customer_data:
				customer = customer_data[0].name
				customer_name = customer_data[0].customer_name
			else:
				c = frappe.new_doc("Customer")
				c.customer_name = frappe.db.get_value("User", frappe.session.user, "full_name")
				c.user = frappe.session.user
				c.customer_type = "Individual"
				c.flags.ignore_permissions = True
				c.insert()
				frappe.db.commit()
				customer = c.name
				customer_name = c.customer_name

			order.customer = customer
			order.customer_name = customer_name
			order.title = customer_name
		return order

	if order.rounded_total == 0:

		order = process_order(order)
		message_en = "Payment verified successfully."
		message_ar = "تم التحقق من الدفع بنجاح."
		order.flags.ignore_permissions = True
		order.submit()
		frappe.db.commit()

		return send_success_response(message_en, message_ar, order)

	payment = False

	pl = frappe.get_all("Payment Log", filters={"document_type": order.doctype, "reference_doc": order.name, "decision": "ACCEPT"}, fields=["*"], order_by="creation asc")
	if pl:
		log = _matching_payment_log(order, pl)
		if not log:
			return _amount_mismatch(order, pl)
		payment = True
		mode_of_payment = frappe.db.get_value("Payment Gateway", log.payment_gateway, "gateway_account")
		reference_name = log.name
		reference_no = log.req_transaction_uuid

	if not payment:
		message_en = "Payment not successful."
		message_ar = "لم تنجح عملية الدفع."

		errors = {
			"error": ["Payment not successful."]
		}
		return send_error_response(message_en, message_ar, errors)

	order = process_order(order)

	order.flags.ignore_permissions = True
	# Do NOT hard-set Active here — before_submit decides Active vs Pending based on
	# start_date (a future-dated pre-renewal must submit as Pending).
	order.submit()
	user = frappe.session.user
	frappe.set_user("Administrator")
	pe = get_payment_entry(
			order.doctype,
			order.name
		)
	frappe.set_user(user)

	pe.update({
		"mode_of_payment": mode_of_payment,
		"reference_no": reference_no,
		"reference_date": getdate(),
		"remarks": "Payment Entry against {} {} via Payment Log {}".format(
			order.doctype, order.name, reference_name
		),
	})

	pe.set_missing_values()
	pe.flags.ignore_permissions = True
	increment_users_subscribed_if_new_customer(order.customer)
	pe.submit()
	frappe.db.set_value("Payment Log", reference_name, "payment_updated", 1)
	frappe.db.commit()
	

	message_en = "Payment verified successfully."
	message_ar = "تم التحقق من الدفع بنجاح."

	return send_success_response(message_en, message_ar, order)


def _matching_payment_log(order, logs):
	"""The accepted payment that paid this order's total, or None.

	The order is submitted, and its Payment Entry booked, for the order's total. That
	is only right when the customer was charged that total: an order changed after its
	payment page was opened (dishes, plan, coupon) would otherwise go through at the
	new total while the card was charged the old one. A log with no amount is from a
	gateway that does not report one and is trusted as before.
	"""
	total = flt(order.rounded_total) or flt(order.grand_total)
	for log in logs:
		if not log.auth_amount or abs(flt(log.auth_amount) - total) <= 0.01:
			return log
	return None


def _amount_mismatch(order, logs):
	"""Leave the order unpaid and flag it, once, for the team to settle."""
	paid = ", ".join(str(flt(log.auth_amount)) for log in logs)
	total = flt(order.rounded_total) or flt(order.grand_total)
	title = "Payment amount mismatch"
	if not frappe.db.exists("Error Log", {"method": title, "reference_name": order.name}):
		frappe.log_error(
			title=title,
			message=(
				"Sales Order {0}: the customer paid {1} but the order total is {2}. "
				"The order was not confirmed. Fix the order to match the payment, or "
				"refund the difference and record it, then confirm the order."
			).format(order.name, paid, total),
			reference_doctype=order.doctype,
			reference_name=order.name,
		)
		frappe.db.commit()

	message_en = (
		"Your payment of {0} QAR does not match the order total of {1} QAR. "
		"Our team will review it and contact you."
	).format(paid, total)
	message_ar = "المبلغ المدفوع ({0} ريال) لا يطابق إجمالي الطلب ({1} ريال). سيقوم فريقنا بمراجعته والتواصل معك.".format(paid, total)
	return send_error_response(message_en, message_ar, {"amount_mismatch": [message_en]})


@frappe.whitelist()
def process_payment(order_id):
	payment_processed = True
	if not payment_processed:
		message_en = "Payment Not Processed"
		message_ar = "Payment Not Processed"

		errors = {
			"error": ["Payment Not Processed"]
		}
		return send_error_response(message_en, message_ar, errors)

	order = frappe.get_doc("Sales Order", order_id, ignore_permmission=True)




def increment_users_subscribed_if_new_customer(customer):

	if not customer:
		return

	try:
		app_settings = frappe.get_single("App Settings")
	except Exception:
		return

	if not app_settings.get("waiting_list"):
		return

	from_date_raw = app_settings.get("from_date")
	to_date_raw = app_settings.get("to_date")

	if not (from_date_raw and to_date_raw):
		return

	from_date = getdate(from_date_raw)
	to_date = getdate(to_date_raw)
	today = getdate(nowdate())
	if not (from_date <= today <= to_date):
		return

	exists = frappe.db.sql(
    """
    SELECT so.name
    FROM `tabSales Order` so
    WHERE so.docstatus = 1
      AND so.subscription_status = 'Active'
      AND so.customer = %s
      AND DATE(so.creation) BETWEEN %s AND %s
      AND EXISTS (
          SELECT 1
          FROM `tabPayment Entry Reference` per
          JOIN `tabPayment Entry` pe ON pe.name = per.parent
          WHERE per.reference_doctype = 'Sales Order'
            AND per.reference_name = so.name
            AND pe.docstatus = 1
      )
    LIMIT 1
    """,
    (customer, from_date, to_date),
)

	if exists:
		return
	current = cint(app_settings.get("users_subscribed") or 0)
	app_settings.users_subscribed = current + 1
	app_settings.save(ignore_permissions=True)
