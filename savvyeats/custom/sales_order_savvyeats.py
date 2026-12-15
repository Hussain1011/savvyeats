import frappe
from frappe.utils import getdate, add_to_date, date_diff, nowdate
from datetime import timedelta
from frappe import _
from savvyeats.api.user import send_error_response, send_success_response
import json

WEEKDAY_MAP = {
	"Monday": 0, "Tuesday": 1, "Wednesday": 2, "Thursday": 3,
	"Friday": 4, "Saturday": 5, "Sunday": 6
}

def validate(self, method):
	if not self.flags.rates_set_by_api:
		preserve_custom_rates(self)
	sales_order_delivery(self)
	if not self.flags.ignore_addresses:
		validate_addresses(self)
	# After sales_order_delivery, so the rules see the order's final schedule.
	from savvyeats.custom.subscription_rules import validate_dashboard_order

	validate_dashboard_order(self)

def preserve_custom_rates(self):
	for item in self.items:
		if item.rate and (not item.price_list_rate or item.price_list_rate != item.rate):
			item.price_list_rate = item.rate
			item.discount_percentage = 0
			item.discount_amount = 0

def before_submit(self, method):
	validate_addresses(self)
	# Date-aware status: a future-dated *renewal* is "Pending" (a scheduled
	# pre-renewal); anything else is "Active".
	# This is the single source of truth for subscription_status on submit.
	# Gated by enable_pre_renewal: while the feature is OFF, everything is Active
	# (unchanged behaviour) — otherwise a future-dated order would be stuck Pending
	# because the activation job is also gated by the flag.
	# Also gated on renewal_of: the app never lets a customer pick a start date
	# earlier than today + buffer_days, so without this every *first* purchase would
	# submit as Pending and be invisible to app builds that predate the feature.
	pre_renewal_on = frappe.db.get_single_value("App Settings", "enable_pre_renewal")
	is_renewal = bool(self.get("renewal_of"))
	if pre_renewal_on and is_renewal and self.start_date and getdate(self.start_date) > getdate():
		self.subscription_status = "Pending"
	else:
		self.subscription_status = "Active"

@frappe.whitelist()
def update_owner(sales_order, owner):
	frappe.db.set_value("Sales Order",sales_order, "owner", owner, update_modified=False)

def sales_order_delivery(self):
	if self.period_type and self.period_count and self.start_date:
		if self.period_type.lower() == "week":
			self.end_date = add_to_date(self.start_date, weeks=self.period_count)
		elif self.period_type.lower() == "month":
			self.end_date = add_to_date(self.start_date, months=self.period_count)

		self.end_date = add_to_date(self.end_date, days=-1)
		self.total_days = date_diff(self.end_date, self.start_date) + 1

	if self.start_date and self.end_date and self.week_plan:
		week_plan = frappe.get_doc("Week Plan", self.week_plan)
		days = [d.day for d in week_plan.days]
		dates, self.delivery_days = delivery_schedule(self.start_date, self.end_date, days, inclusive=True)
		self.delivery_dates = []
		idx = 0
		for d in dates:
			self.append("delivery_dates", {"delivery_date": d, "day": d.strftime("%A"), "status": "Pending"})
			self.end_date = d
			if idx == 0:
				self.actual_start_date = d

			self.actual_end_date = d
			idx += 1
	
	if self.pause_start_date and self.pause_end_date:
		if getdate(self.pause_end_date) <= getdate(self.pause_start_date):
			frappe.throw(_("Pause End Date must be after Pause Start Date"))






def validate_addresses(self, throw=True):
	if not self.addresses:
		if throw:
			frappe.throw(_("Addresses are mandatory to Proceed"))
		else:
			message_en = "Addresses are mandatory to proceed."
			message_ar = "العناوين إلزامية للمتابعة."

			errors = {
				"error": ["Addresses are mandatory to proceed."]
			}
			return send_error_response(message_en, message_ar, errors)

	days = {"Monday": None, "Tuesday": None, "Wednesday": None, "Thursday": None, "Friday": None, "Saturday": None, "Sunday": None}

	for d in self.addresses:
		address = frappe.get_doc("Address", d.address, ignore_permmission=True)
		for day in address.delivery_days:
			if days[day.day]:
				error = _("Day <b>{0}</b> Already in Address <b>{1}</b>".format(day, days[day.day]))
				if throw:
					frappe.throw(error)
				else:
					message_en = "Duplicate day detected across addresses."
					message_ar = "تم اكتشاف يوم مكرر بين العناوين."

					errors = {
						"error": ["Duplicate day detected across addresses."]
					}
					return send_error_response(message_en, message_ar, errors)

			days[day.day] = address.name

	for d in self.delivery_dates:
		if not days[d.day]:
			error = _("No Address Found for Day <b>{0}</b>".format(d.day))
			if throw:
				frappe.throw(error)
			else:
				message_en = "Select an address for all days before proceeding."
				message_ar = "حدد عنوانًا لجميع الأيام قبل المتابعة."

				errors = {
					"error": ["Select an address for all days before proceeding."]
				}
				return send_error_response(message_en, message_ar, errors)
		d.address = days[d.day]

	self.customer_address = self.addresses[0].address

	if throw:
		return self

	return send_success_response("", "", self)


def delivery_schedule(start_date, end_date, planned_days, inclusive=True):
	if not (start_date and end_date and planned_days):
		return [], 0

	start_date = getdate(start_date)
	end_date = getdate(end_date)

	if end_date < start_date:
		return [], 0

	allowed = {WEEKDAY_MAP[d] for d in planned_days if d in WEEKDAY_MAP}
	if not allowed:
		return [], 0

	last = end_date if inclusive else end_date - timedelta(days=1)
	cur = start_date
	dates = []
	while cur <= last:
		if cur.weekday() in allowed:
			dates.append(cur)
		cur += timedelta(days=1)
	return dates, len(dates)


@frappe.whitelist()
def get_delivery_dates(doc):
	if isinstance(doc, str):
		doc = json.loads(doc)
	if doc:
		doc = frappe.get_doc(doc)
	sales_order_delivery(doc)
	return doc


def add_items_to_order(doc):
	if isinstance(doc, str):
		doc = json.loads(doc)
	if doc:
		doc = frappe.get_doc(doc)

	pricing = frappe.get_doc("Dish Plan Pricing", doc.dish_plan_pricing)
	


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def item_query(doctype, txt, searchfield, start, page_len, filters, as_dict=False):
	return frappe.db.sql("""
		SELECT 
			t1.item_code, 
			t1.item_name, 
			t1.meal, 
		CASE 
			WHEN t1.default = 1 THEN 'Default' 
			ELSE ''
			END AS default_label
		FROM `tabDish Schedule Items` AS t1
		INNER JOIN `tabDish Schedule` AS t2
			ON t1.parent = t2.name
		WHERE t2.status = 'Published'
			AND t1.meal = %(meal)s
			AND t2.date = %(date)s
			AND t1.dish_plan = %(dish_plan)s
		ORDER BY
			IF(LOCATE(%(_txt)s, t1.item_code), LOCATE(%(_txt)s, t1.item_code), 99999),
			IF(LOCATE(%(_txt)s, t1.item_name), LOCATE(%(_txt)s, t1.item_name), 99999),
			t1.default DESC
	""", {
		"meal": filters["meal"],
		"date": filters["available_on"],
		"dish_plan": filters["dish_plan"],
		"txt": "%%%s%%" % txt,
		"_txt": txt.replace("%", ""),
	},
	as_dict=as_dict)


def has_website_permission(doc, ptype, user, verbose=False):
	if ptype == "print":
		return True

	return False



