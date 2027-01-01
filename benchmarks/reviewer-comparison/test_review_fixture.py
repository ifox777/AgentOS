import unittest

from checkout import checkout_total
from pricing import format_total
from sessions import Message, activity


class CheckoutTests(unittest.TestCase):
    def test_existing_checkout(self):
        self.assertEqual(checkout_total([(125, 2), (350, 1)]), 600)

    def test_formatting(self):
        self.assertEqual(format_total(605), "6.05")


class ActivityTests(unittest.TestCase):
    def test_delivery_identity(self):
        messages = [
            Message("event-1", "first"),
            Message("event-1", "edited duplicate"),
            Message("event-2", "first"),
        ]
        self.assertEqual(activity(messages), ["first", "first"])

    def test_independent_messages(self):
        self.assertEqual(activity([Message("event-1", "a"), Message("event-2", "b")]), ["a", "b"])
