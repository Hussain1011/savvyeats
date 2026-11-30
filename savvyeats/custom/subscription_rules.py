"""The mobile app's subscription rules, enforced on the server.

The app checks these in its plan builder and checkout (see the Flutter cubits named
below); nothing on the server did. They live here so the Subscription Dashboard and
the Sales Order validate hook apply one and the same set:

* the dashboard checks a payload before it creates anything;
* validate_dashboard_order checks a dashboard-made draft on every later save, from
  the desk form, the dashboard or the app's own API.

Only the app's own rules are here. Dashboard-only limits (no MY WAY plans, a
pricing must exist) stay in the dashboard, so a customer who takes a dashboard
draft somewhere the app allows is not stopped by them.
"""

import frappe
from frappe import _
from frappe.utils import add_days, cint, getdate, today

from savvyeats.api.utils import MY_WAY_UI_TYPE

COUNTRY_CODE = "974"
WEEK_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# App fallbacks when App Settings leaves the period limits empty (SelectPhaseCubit).
DEFAULT_MAX_WEEKS = 52
DEFAULT_MAX_MONTHS = 24
# A week plan must deliver at least this many days (SelectDeliveryDaysCubit).
MIN_WEEK_PLAN_DAYS = 5
# Without a plan end date, the latest start is this many days after the earliest.
START_WINDOW_DAYS = 365
MEAL_CHOICES = ("User Select Meal", "Savvy Choice")


def start_window(plan):
	"""Earliest and latest start dates the app's date picker offers for this plan
	(SelectStartDateCubit), so the two never disagree.

	Earliest: today + 1 + buffer_days, moved later to the plan's own start when it
	is date-limited, else to App Settings' start date when that is in the future.
	The kitchen-buffer floor also keeps a draft clear of update_expired_orders.
	Latest: the plan's end date when date-limited, else a year after the earliest.
	"""
	settings = frappe.get_cached_doc("App Settings")
	today_date = getdate(today())
	earliest = add_days(today_date, 1 + max(cint(settings.buffer_days), 0))

	if plan.has_date_limit and plan.start_date and getdate(plan.start_date) > earliest:
		earliest = getdate(plan.start_date)
	elif settings.start_date and getdate(settings.start_date) > today_date:
		earliest = max(getdate(settings.start_date), earliest)

	if plan.has_date_limit and plan.end_date:
		latest = max(getdate(plan.end_date), today_date, earliest)
	else:
		latest = add_days(earliest, START_WINDOW_DAYS)
	return earliest, latest


def period_limit(period_type):
	settings = frappe.get_cached_doc("App Settings")
	if period_type == "Week":
		return cint(settings.max_weeks) if cint(settings.max_weeks) >= 1 else DEFAULT_MAX_WEEKS
	if period_type == "Month":
		return cint(settings.max_months) if cint(settings.max_months) >= 1 else DEFAULT_MAX_MONTHS
	return None


def week_plan_days(week_plan):
	if not week_plan or not frappe.db.exists("Week Plan", week_plan):
		return set()
	return {d.day for d in frappe.get_cached_doc("Week Plan", week_plan).days}


def local_phone(value):
	"""The local digits of a Qatar number, with any 00 / +974 / 974 prefix removed."""
	digits = "".join(c for c in (value or "") if c.isdigit())
	if digits.startswith("00"):
		digits = digits[2:]
	if digits.startswith(COUNTRY_CODE) and len(digits) > 8:
		digits = digits[len(COUNTRY_CODE):]
	return digits


def contact_phone_error(value):
	"""The app's checkout takes digits only after a fixed +974 prefix. A delivery
	contact may be a landline, so it need not be a mobile, but every Qatar number
	has 8 digits."""
	if value and len(local_phone(value)) != 8:
		return _("Delivery contact phone must be 8 digits.")
	return None


def plan_rule_errors(data, plan, check_start=True, check_slot=True):
	"""The plan builder's rules for `data` (meals, week_plan, period_type,
	period_count, start_date, delivery_time_slot, meal_choice) on `plan`.

	check_start / check_slot: the app checks the start date and time slot when they
	are picked, and the start window moves forward every day. On a saved draft they
	are only rechecked when they change, so yesterday's valid draft keeps saving.
	"""
	errors = []
	plan_meals = {m.meal: m for m in plan.meals}
	selected = data.get("meals") or []
	if not selected:
		errors.append(_("Select at least one meal."))
	for meal in selected:
		if meal not in plan_meals:
			errors.append(_("Meal {0} is not part of {1}.").format(meal, plan.name))
	for meal, row in plan_meals.items():
		if row.mandatory and meal not in selected:
			errors.append(_("Meal {0} is mandatory for {1}.").format(meal, plan.name))

	week_plan = data.get("week_plan")
	if week_plan not in [wp.week_plan for wp in plan.week_plans]:
		errors.append(_("Select a Week Plan of {0}.").format(plan.name))
	elif len(week_plan_days(week_plan)) < MIN_WEEK_PLAN_DAYS:
		errors.append(_("Week Plan {0} must deliver at least {1} days a week.").format(week_plan, MIN_WEEK_PLAN_DAYS))

	period_type = data.get("period_type")
	period_count = cint(data.get("period_count"))
	limit = period_limit(period_type)
	if limit is None:
		errors.append(_("Select a period (Week or Month)."))
	elif not 1 <= period_count <= limit:
		errors.append(_("Number of {0}s must be between 1 and {1}.").format(period_type.lower(), limit))

	if not data.get("start_date"):
		errors.append(_("Select a Start Date."))
	elif check_start:
		earliest, latest = start_window(plan)
		if not earliest <= getdate(data.start_date) <= latest:
			errors.append(
				_("Start Date must be between {0} and {1}.").format(
					frappe.format(earliest, "Date"), frappe.format(latest, "Date")
				)
			)

	slot = data.get("delivery_time_slot")
	if not slot:
		errors.append(_("Select a Delivery Time Slot."))
	elif check_slot and not frappe.db.get_value("Delivery Time Slot", slot, "enabled"):
		errors.append(_("Delivery Time Slot {0} is not available.").format(slot))

	if (data.get("meal_choice") or "User Select Meal") not in MEAL_CHOICES:
		errors.append(_("Select a valid Meal Choice."))

	return errors


def new_address_errors(rows):
	"""The app's add-address form: location, label, zone, street, building and unit
	are required; instructions are optional. The dashboard also asks for the
	address's delivery days, which the app's checkout assigns."""
	errors = []
	for i, row in enumerate(rows or [], start=1):
		row = frappe._dict(row)
		label = (row.address_title or "").strip() or _("New address {0}").format(i)
		missing = [
			title
			for field, title in (
				("address_title", _("Label")),
				("zone", _("Zone")),
				("street_no", _("Street No")),
				("building_no", _("Building No")),
				("unit_no", _("Unit No")),
			)
			if not str(row.get(field) or "").strip()
		]
		if missing:
			errors.append(_("{0}: {1} required.").format(label, ", ".join(missing)))
		if not row.get("delivery_days"):
			errors.append(_("{0}: select at least one delivery day.").format(label))
		try:
			lat, lng = float(row.latitude), float(row.longitude)
			valid = -90 <= lat <= 90 and -180 <= lng <= 180 and not (lat == 0 and lng == 0)
		except (TypeError, ValueError):
			valid = False
		if not valid:
			errors.append(_("{0}: a valid location (latitude and longitude) is required.").format(label))
	return errors


def address_coverage(data, needed_days):
	"""The app's checkout address check (DeliveryAddressCubit), for addresses that
	may not exist yet: which address delivers on each weekday, and the problems —
	no address, a day on two addresses, a needed day on none.
	"""
	coverage = {day: [] for day in WEEK_DAYS}
	issues = []
	sources = [
		(
			frappe.db.get_value("Address", name, "address_title") or name,
			frappe.get_all("Address Delivery Days", filters={"parent": name, "parenttype": "Address"}, pluck="day"),
		)
		for name in data.get("addresses") or []
	]
	sources += [((r.get("address_title") or _("New address")), r.get("delivery_days") or []) for r in data.get("new_addresses") or []]

	for label, days in sources:
		for day in days:
			if day in coverage:
				coverage[day].append(label)

	if not sources:
		issues.append(_("Add at least one delivery address."))
	for day in WEEK_DAYS:
		if len(coverage[day]) > 1:
			issues.append(_("{0} is set on more than one address: {1}.").format(day, ", ".join(coverage[day])))
		elif day in needed_days and not coverage[day]:
			issues.append(_("No address delivers on {0}.").format(day))

	return {
		"needed_days": [day for day in WEEK_DAYS if day in needed_days],
		"coverage": coverage,
		"address_issues": issues,
	}


def validate_dashboard_order(doc):
	"""Sales Order validate: hold a Subscription Dashboard draft to the app's rules.

	Draft saves only. The app submits an order in verify_payment after SkipCash has
	taken the money, so a rule that failed there would leave a paid order unsubmitted.

	Each part is checked only where the draft has it — a dashboard draft may still
	lack a plan or addresses, which the customer adds in the app:

	* plan rules when a plan is set (MY WAY plans keep their own builder rules);
	* address coverage when the addresses change, against the plan's delivery days
	  when there is one — the app checks it at checkout, which changes them;
	* the delivery contact phone when it changes.
	"""
	if not doc.get("created_from_dashboard") or doc.docstatus != 0:
		return

	before = doc.get_doc_before_save()

	def changed(field):
		return not before or before.get(field) != doc.get(field)

	errors = []
	plan = None
	if doc.get("dish_plan") and frappe.db.exists("Dish Plan", doc.dish_plan):
		plan = frappe.get_cached_doc("Dish Plan", doc.dish_plan)

	if plan and plan.ui_type != MY_WAY_UI_TYPE:
		data = frappe._dict(
			meals=[m.meal for m in doc.get("meals") or [] if m.meal],
			week_plan=doc.get("week_plan"),
			period_type=doc.get("period_type"),
			period_count=doc.get("period_count"),
			start_date=doc.get("start_date"),
			delivery_time_slot=doc.get("delivery_time_slot"),
			meal_choice=doc.get("meal_choice"),
		)
		errors += plan_rule_errors(
			data,
			plan,
			check_start=changed("start_date") or changed("dish_plan"),
			check_slot=changed("delivery_time_slot"),
		)

	addresses = [row.address for row in doc.get("addresses") or [] if row.address]
	before_addresses = [row.address for row in before.get("addresses") or []] if before else None
	if addresses and addresses != before_addresses:
		needed = week_plan_days(doc.get("week_plan")) if plan else set()
		errors += address_coverage({"addresses": addresses}, needed)["address_issues"]

	if changed("contact_phone"):
		error = contact_phone_error(doc.get("contact_phone"))
		if error:
			errors.append(error)

	if errors:
		frappe.throw(
			"<br>".join(map(frappe.utils.escape_html, errors)),
			title=_("Subscription does not meet the app's rules"),
		)
