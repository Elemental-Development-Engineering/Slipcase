"""ISO 4217 currency codes accepted for ``holdings.currency_code`` (INV-06, D6).

The service checks the code list (domain-model INV-06); SQL only checks the ``[A-Z]{3}`` shape.
The set is the ISO 4217 list of circulating currencies, plus a few recently withdrawn codes so an
older purchase can still be recorded. Precious metals, fund/bond units, ``XTS`` (testing) and
``XXX`` (no currency) are not purchase currencies and are excluded.
"""

from __future__ import annotations

__all__ = ["CURRENCY_CODES", "is_currency_code"]

_ACTIVE = """
AED AFN ALL AMD AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD
CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP
GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD
KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN
NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP
SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VED VES
VND VUV WST XAF XCD XCG XOF XPF YER ZAR ZMW ZWG
"""

#: Withdrawn recently enough that a household may still record a purchase made in them.
_RECENTLY_WITHDRAWN = "ANG CUC HRK SLL ZWL"

CURRENCY_CODES: frozenset[str] = frozenset((_ACTIVE + " " + _RECENTLY_WITHDRAWN).split())


def is_currency_code(code: str) -> bool:
    return code in CURRENCY_CODES
