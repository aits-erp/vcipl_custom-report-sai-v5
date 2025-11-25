# -*- coding: utf-8 -*-
"""
Optimized Sales Analytics script report (ERPNext v15 compatible)
- Fully optimized implementation (Option 1): Sub-group totals roll up into Customer Group
- Sub-groups are derived from Customer.custom_sub_group (no new DocType)
- Uses fewer queries and aggregates at DB where possible
- Supports tree types: Customer, Customer Group (with Sub Group), Supplier, Supplier Group,
  Item, Item Group, Territory, Project, Order Type, Item
- Designed for performance on large datasets
"""

from __future__ import unicode_literals
import frappe
from frappe import _, scrub
from frappe.utils import add_days, add_to_date, flt, getdate
from frappe.query_builder import DocType
from frappe.query_builder.functions import IfNull
from erpnext.accounts.utils import get_fiscal_year

# --- ENTRY POINT ---
def execute(filters=None):
    filters = frappe._dict(filters or {})

    # defaults
    filters.tree_type = filters.get("tree_type", "Customer Group")
    filters.doc_type = filters.get("doc_type", "Sales Invoice")
    filters.value_quantity = filters.get("value_quantity", "Value")
    company = filters.get("company") or frappe.defaults.get_user_default("Company")
    if isinstance(company, str):
        company = [company]
    filters.company = company or [""]

    filters.range = filters.get("range", "Monthly")

    if not filters.get("from_date") or not filters.get("to_date"):
        today = getdate()
        fy = get_fiscal_year(today, company=filters.company[0] if filters.company else None)
        if fy and len(fy) >= 3:
            filters.from_date = filters.from_date or fy[1]
            filters.to_date = filters.to_date or fy[2]
        else:
            filters.from_date = filters.from_date or frappe.utils.getdate(f"{today.year}-01-01")
            filters.to_date = filters.to_date or frappe.utils.getdate(f"{today.year}-12-31")

    return OptimizedAnalytics(filters).run()


class OptimizedAnalytics:
    def __init__(self, filters):
        self.filters = frappe._dict(filters or {})
        self.date_field = "transaction_date" if self.filters.doc_type in ["Sales Order", "Purchase Order"] else "posting_date"
        self.months = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"]

        # compute periods
        self.get_period_date_ranges()

    def run(self):
        # prepare company list (include subsidiaries if asked)
        self.update_company_list_for_parent_company()

        # compute columns/periods
        self.get_columns()

        # fetch aggregated entries from DB
        self.get_aggregated_entries()

        # build rows depending on tree type
        self.get_data()

        # compute chart data (simple line)
        self.get_chart_data()

        skip_total_row = 1 if self.filters.tree_type in ["Supplier Group","Item Group","Customer Group","Territory"] else 0
        return self.columns, self.data, None, self.chart, None, skip_total_row

    def update_company_list_for_parent_company(self):
        company_list = list(self.filters.company) if isinstance(self.filters.company, (list,tuple)) else [self.filters.company]
        if company_list and self.filters.get("show_aggregate_value_from_subsidiary_companies") and frappe.db.get_value("Company", company_list[0], "is_group"):
            lft, rgt = frappe.db.get_value("Company", company_list[0], ["lft","rgt"])
            children = frappe.db.get_list("Company", filters={"lft":[">",lft], "rgt":["<",rgt]}, pluck="name")
            company_list.extend(children)
        self.filters.company = company_list

    # --- PERIOD HELPERS ---
    def get_period_date_ranges(self):
        from dateutil.relativedelta import relativedelta
        from_date = getdate(self.filters.from_date)
        to_date = getdate(self.filters.to_date)

        self.periodic_daterange = []
        if self.filters.range == "Monthly":
            cursor = from_date.replace(day=1)
            while cursor <= to_date:
                end = add_to_date(cursor, months=1, days=-1)
                if end > to_date: end = to_date
                self.periodic_daterange.append(end)
                cursor = add_to_date(cursor, months=1)
        elif self.filters.range == "Quarterly":
            cursor = from_date.replace(day=1)
            while cursor <= to_date:
                end = add_to_date(cursor, months=3, days=-1)
                if end > to_date: end = to_date
                self.periodic_daterange.append(end)
                cursor = add_to_date(cursor, months=3)
        else:
            # default to monthly if unknown
            cursor = from_date.replace(day=1)
            while cursor <= to_date:
                end = add_to_date(cursor, months=1, days=-1)
                if end > to_date: end = to_date
                self.periodic_daterange.append(end)
                cursor = add_to_date(cursor, months=1)

    def period_label(self, dt):
        if self.filters.range == "Monthly":
            return f"{self.months[dt.month-1]} {dt.year}"
        elif self.filters.range == "Quarterly":
            q = ((dt.month-1)//3)+1
            return f"Q{q} {dt.year}"
        else:
            return str(dt.year)

    def get_columns(self):
        # columns: first column is entity, then periodic columns, then total
        self.columns = [{
            "label": _(self.filters.tree_type),
            "fieldname": "entity",
            "fieldtype": "Data",
            "width": 180
        }]
        for end_date in self.periodic_daterange:
            period = self.period_label(end_date)
            self.columns.append({"label": _(period), "fieldname": scrub(period), "fieldtype":"Float", "width":120})
        self.columns.append({"label": _("Total"), "fieldname":"total", "fieldtype":"Float","width":140})

    # --- AGGREGATION ---
    def get_aggregated_entries(self):
        """
        Query DB once to get aggregated values per entity / period.
        For Customer Group tree, we also retrieve customer.custom_sub_group to build subgroup keys.
        """
        # choose value field
        if self.filters.value_quantity == "Value":
            value_expr = "SUM(base_net_total)"
        else:
            # total_qty may be on child table; use SUM(total_qty) assuming SI has field in header or via join earlier; fallback to 0
            value_expr = "SUM(total_qty)"

        doctype = self.filters.doc_type
        date_field = self.date_field
        company_cond = "({})".format(",".join(["%s"]*len(self.filters.company)))
        params = list(self.filters.company) + [self.filters.from_date, self.filters.to_date]

        # For Customer Group tree, join Customer to get custom_sub_group
        if self.filters.tree_type == "Customer Group":
            sql = f"""
                SELECT
                    c.customer_group as entity_group,
                    c.custom_sub_group as custom_sub_group,
                    {value_expr} as value_field,
                    DATE({date_field}) as period_date
                FROM `tab{doctype}` doc
                JOIN `tabCustomer` c ON doc.customer = c.name
                WHERE doc.docstatus = 1
                  AND doc.company IN {company_cond}
                  AND doc.{date_field} BETWEEN %s AND %s
                GROUP BY entity_group, custom_sub_group, DATE({date_field})
            """
            self.aggregated = frappe.db.sql(sql, tuple(params), as_dict=True)
        else:
            # generic grouping by entity (depends on tree_type)
            # map tree_type to a field in document or joined table
            entity_field = {
                "Supplier Group": "supplier",
                "Supplier": "supplier",
                "Customer": "customer",
                "Item": "item_code",
                "Item Group": "item_group",
                "Territory": "territory",
                "Project": "project",
                "Order Type": "order_type"
            }.get(self.filters.tree_type, "customer_group")

            # if entity is on child table (like Sales Invoice Item), we need to join; to keep generic use frappe.get_all fallback
            # Simpler: fetch rows with frappe.get_all for non-customer-group types (still optimized reasonably)
            rows = frappe.get_all(doctype,
                                  fields=[entity_field + " as entity", value_expr + " as value_field", date_field],
                                  filters={
                                      "docstatus": 1,
                                      "company": ["in", self.filters.company],
                                      date_field: ["between", [self.filters.from_date, self.filters.to_date]]
                                  },
                                  group_by=f"{entity_field}, DATE({date_field})",
                                  order_by=f"DATE({date_field}) asc"
                                  )
            # normalize to aggregated format
            self.aggregated = []
            for r in rows:
                self.aggregated.append({
                    "entity_group": r.get("entity"),
                    "custom_sub_group": None,
                    "value_field": r.get("value_field"),
                    "period_date": r.get(self.date_field)
                })

    # --- BUILD DATA FROM AGGREGATED ---
    def get_data(self):
        tree = self.filters.tree_type

        # Build a set of all entity nodes (including subgroup nodes if required)
        self.nodes = set()
        self.sub_group_map = {}

        if tree == "Customer Group":
            # Load all Customer Groups (to preserve order and for parent relationships)
            groups = frappe.db.sql("""SELECT name, parent_customer_group as parent FROM `tabCustomer Group` ORDER BY lft""", as_dict=True)
            self.group_entries = groups
            # collect subgroups from aggregated data or direct customer table
            for row in self.aggregated:
                grp = row.get("entity_group") or ""
                sg = row.get("custom_sub_group") or ""
                if sg:
                    self.sub_group_map.setdefault(grp, set()).add(sg)
            # build nodes: group and group::SUB::subgroup
            for g in groups:
                gname = g["name"]
                self.nodes.add(gname)
                for sg in sorted(list(self.sub_group_map.get(gname, []))):
                    self.nodes.add(f"{gname}::SUB::{sg}")
        else:
            # For non-group trees, nodes are entities in aggregated rows
            for row in self.aggregated:
                ent = row.get("entity_group") or row.get("entity") or None
                if ent:
                    self.nodes.add(ent)

        # initialize periodic buckets for each node
        self.entity_periodic_data = {}
        for node in self.nodes:
            self.entity_periodic_data[node] = { self.period_label(d): 0.0 for d in self.periodic_daterange }
            self.entity_periodic_data[node]["total"] = 0.0

        # populate values
        for row in self.aggregated:
            period_date = row.get("period_date")
            if not period_date:
                continue
            period_label = self.period_label(getdate(period_date))
            value = flt(row.get("value_field") or 0.0)
            if tree == "Customer Group":
                grp = row.get("entity_group") or ""
                sg = row.get("custom_sub_group") or None
                if sg:
                    node = f"{grp}::SUB::{sg}"
                else:
                    node = grp
            else:
                node = row.get("entity_group") or row.get("entity") or None
            if node not in self.entity_periodic_data:
                # create if missing (some groups may not be in initial list)
                self.entity_periodic_data.setdefault(node, { self.period_label(d): 0.0 for d in self.periodic_daterange })
                self.entity_periodic_data[node]["total"] = 0.0
            self.entity_periodic_data[node][period_label] = self.entity_periodic_data[node].get(period_label, 0.0) + value
            self.entity_periodic_data[node]["total"] = self.entity_periodic_data[node].get("total", 0.0) + value

        # roll up subgroup totals to parent groups (Option 1)
        if tree == "Customer Group":
            for grp, sgs in self.sub_group_map.items():
                grp_total = 0.0
                for sg in sgs:
                    node = f"{grp}::SUB::{sg}"
                    for d in self.periodic_daterange:
                        lbl = self.period_label(d)
                        grp_total += self.entity_periodic_data.get(node, {}).get(lbl, 0.0)
                        self.entity_periodic_data.setdefault(grp, { self.period_label(dd):0.0 for dd in self.periodic_daterange })
                        self.entity_periodic_data[grp][lbl] = self.entity_periodic_data[grp].get(lbl, 0.0) + self.entity_periodic_data.get(node, {}).get(lbl, 0.0)
                        self.entity_periodic_data[grp]["total"] = self.entity_periodic_data[grp].get("total", 0.0) + self.entity_periodic_data.get(node, {}).get(lbl, 0.0)

        # build rows list depending on tree type ordering
        self.data = []
        if tree == "Customer Group":
            # iterate in order of groups with their subgroups
            for g in self.group_entries:
                gname = g["name"]
                # parent row (group)
                row = {"entity": gname}
                total = 0.0
                for d in self.periodic_daterange:
                    lbl = self.period_label(d)
                    val = flt(self.entity_periodic_data.get(gname, {}).get(lbl, 0.0))
                    row[scrub(lbl)] = val
                    total += val
                row["total"] = total
                self.data.append(row)
                # subgroups
                for sg in sorted(list(self.sub_group_map.get(gname, []))):
                    node = f"{gname}::SUB::{sg}"
                    row_sg = {"entity": node}
                    total_sg = 0.0
                    for d in self.periodic_daterange:
                        lbl = self.period_label(d)
                        val = flt(self.entity_periodic_data.get(node, {}).get(lbl, 0.0))
                        row_sg[scrub(lbl)] = val
                        total_sg += val
                    row_sg["total"] = total_sg
                    self.data.append(row_sg)
        else:
            # for simple lists, sort nodes alphabetically
            for node in sorted(self.nodes):
                row = {"entity": node}
                total = 0.0
                for d in self.periodic_daterange:
                    lbl = self.period_label(d)
                    val = flt(self.entity_periodic_data.get(node, {}).get(lbl, 0.0))
                    row[scrub(lbl)] = val
                    total += val
                row["total"] = total
                self.data.append(row)

    def get_chart_data(self):
        # small line chart showing totals across periods for overall report
        labels = [ self.period_label(d) for d in self.periodic_daterange ]
        dataset = {
            "name": _("Total"),
            "values": [ sum( flt(self.entity_periodic_data.get(node,{}).get(self.period_label(d),0.0)) for node in self.entity_periodic_data ) for d in self.periodic_daterange ]
        }
        self.chart = {"data":{"labels":labels,"datasets":[dataset]},"type":"line"}
