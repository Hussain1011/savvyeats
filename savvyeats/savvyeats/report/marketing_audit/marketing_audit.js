// Marketing Audit: signups, subscription funnel, orders and cancellations.

frappe.query_reports["Marketing Audit"] = {
	filters: [
		{
			fieldname: "view",
			label: __("View"),
			fieldtype: "Select",
			options: ["Summary", "Funnel", "Orders", "Cancellations"],
			default: "Summary",
			reqd: 1,
			on_change: (report) => {
				toggle_filters(report);
				report.refresh();
			},
		},
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			default: "2025-11-01",
			reqd: 1,
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
		{
			fieldname: "plan",
			label: __("Plan"),
			fieldtype: "Select",
			options: [""],
		},
		{
			fieldname: "include_zero_value",
			label: __("Include Zero-Value Orders"),
			fieldtype: "Check",
			default: 0,
			description: __("Orders with no value are mostly tests, so they are left out by default."),
		},
	],

	onload(report) {
		toggle_filters(report);
		frappe
			.call("savvyeats.savvyeats.report.subscription_report.subscription_report.get_plan_groups")
			.then((r) => {
				const filter = report.get_filter("plan");
				filter.df.options = [""].concat(r.message || []);
				filter.refresh();
			});
	},
};

function toggle_filters(report) {
	const view = report.get_filter_value("view");
	const per_order = ["Orders", "Cancellations"].includes(view);
	report.toggle_filter_display("plan", !per_order);
	report.toggle_filter_display("include_zero_value", !per_order);
}
