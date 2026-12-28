def category_totals(expenses, minimum=0):
    totals = {}
    for category, amount in expenses:
        totals[category] = totals.get(category, 0) + amount

    selected = [(category, total) for category, total in totals.items()
                if total >= minimum]
    return sorted(selected, key=lambda item: (-item[1], item[0]))
