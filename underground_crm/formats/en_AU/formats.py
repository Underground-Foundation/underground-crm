"""
Australian English formats, which Django reads from here before its own because FORMAT_MODULE_PATH
names this package. A format that is not defined here is still Django's own.
"""

from django.conf.locale.en_AU import formats as django_formats

# Django writes times with the "P" code, which turns 12:00 p.m. into "noon" and 12:00 a.m. into
# "midnight". These formats write the hours and minutes with "am" or "pm" instead, so that noon is
# shown as "12:00pm" (✅), and leave the dates as Django has them.
TWELVE_HOUR_TIME = "g:ia"
TIME_FORMAT = TWELVE_HOUR_TIME
DATETIME_FORMAT = django_formats.DATETIME_FORMAT.replace("P", TWELVE_HOUR_TIME)
