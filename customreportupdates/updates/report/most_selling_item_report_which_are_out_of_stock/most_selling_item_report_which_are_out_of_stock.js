frappe.query_reports["Most selling Item Report which are out of stock"] = {
    filters: [
        
        {
            fieldname: "item_group",
            label: __("Item Group"),
            fieldtype: "Link",
            options: "Item Group",
            reqd: 0
        }
    ]
};
