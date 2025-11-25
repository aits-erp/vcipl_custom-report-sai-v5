import frappe

def execute(filters=None):
    if not filters:
        filters = {}

    columns = [
        {"label": "Item Code", "fieldname": "item_code", "fieldtype": "Link", "options": "Item"},
        {"label": "Item Name", "fieldname": "item_name", "fieldtype": "Data"},
        {"label": "Item Group", "fieldname": "item_group", "fieldtype": "Link", "options": "Item Group"},
        {"label": "Total Amount Sold", "fieldname": "total_amount", "fieldtype": "Currency"},
        {"label": "Total Qty Sold", "fieldname": "total_qty", "fieldtype": "Float"},
        {"label": "Actual Qty (All WH)", "fieldname": "actual_qty", "fieldtype": "Float"},
        {"label": "Safety Stock", "fieldname": "safety_stock", "fieldtype": "Float"},
        {"label": "Shortage Qty", "fieldname": "shortage_qty", "fieldtype": "Float"},
    ]

    data = get_data(filters)
    return columns, data


def get_data(filters):
    params = {}
    conditions = ""

    if filters.get("from_date"):
        conditions += " AND si.posting_date >= %(from_date)s"
        params["from_date"] = filters["from_date"]

    if filters.get("to_date"):
        conditions += " AND si.posting_date <= %(to_date)s"
        params["to_date"] = filters["to_date"]

    if filters.get("item_group"):
        conditions += " AND i.item_group = %(item_group)s"
        params["item_group"] = filters["item_group"]

    query = f"""
        SELECT
            sii.item_code,
            i.item_name,
            i.item_group,

            SUM(sii.amount) AS total_amount,
            SUM(sii.qty) AS total_qty,

            COALESCE((SELECT SUM(b.actual_qty)
                      FROM `tabBin` b
                      WHERE b.item_code = sii.item_code), 0) AS actual_qty,

            COALESCE(i.safety_stock, 0) AS safety_stock,

            CASE
                WHEN COALESCE(i.safety_stock, 0) >
                     COALESCE((SELECT SUM(b2.actual_qty)
                               FROM `tabBin` b2
                               WHERE b2.item_code = sii.item_code), 0)
                THEN COALESCE(i.safety_stock, 0) -
                     COALESCE((SELECT SUM(b3.actual_qty)
                               FROM `tabBin` b3
                               WHERE b3.item_code = sii.item_code), 0)
                ELSE 0
            END AS shortage_qty

        FROM `tabSales Invoice Item` sii
        JOIN `tabSales Invoice` si ON sii.parent = si.name
        JOIN `tabItem` i ON i.name = sii.item_code

        WHERE si.docstatus = 1
        {conditions}

        GROUP BY sii.item_code
        ORDER BY total_amount DESC
    """

    return frappe.db.sql(query, params, as_dict=True)
