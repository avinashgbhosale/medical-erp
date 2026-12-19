from decimal import Decimal, ROUND_HALF_UP

ONES = (
    "Zero",
    "One",
    "Two",
    "Three",
    "Four",
    "Five",
    "Six",
    "Seven",
    "Eight",
    "Nine",
    "Ten",
    "Eleven",
    "Twelve",
    "Thirteen",
    "Fourteen",
    "Fifteen",
    "Sixteen",
    "Seventeen",
    "Eighteen",
    "Nineteen",
)
TENS = ("", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety")


def _under_thousand(number):
    words = []
    hundreds, remainder = divmod(number, 100)
    if hundreds:
        words.extend((ONES[hundreds], " Hundred"))
    if remainder:
        if words:
            words.append(" ")
        if remainder < 20:
            words.append(ONES[remainder])
        else:
            tens, ones = divmod(remainder, 10)
            words.append(TENS[tens])
            if ones:
                words.extend((" ", ONES[ones]))
    return "".join(words)


def amount_in_words(amount):
    rupees = int(Decimal(str(amount)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if rupees == 0:
        return "Rupees Zero Only"

    groups = []
    crore, rupees = divmod(rupees, 10_000_000)
    lakh, rupees = divmod(rupees, 100_000)
    thousand, rupees = divmod(rupees, 1_000)
    if crore:
        groups.append(f"{_under_thousand(crore)} Crore")
    if lakh:
        groups.append(f"{_under_thousand(lakh)} Lakh")
    if thousand:
        groups.append(f"{_under_thousand(thousand)} Thousand")
    if rupees:
        groups.append(_under_thousand(rupees))
    return "Rupees " + " ".join(groups) + " Only"
