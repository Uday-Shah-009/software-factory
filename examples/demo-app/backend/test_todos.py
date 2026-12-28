import unittest
import todos

class TodoTests(unittest.TestCase):
    def setUp(self): todos.reset()
    def test_add(self):
        self.assertEqual(todos.add("  buy  milk "), {"id": 1, "title": "buy milk", "done": False})
    def test_blank_refused(self):
        with self.assertRaises(ValueError): todos.add("  ")
    def test_all(self):
        todos.add("a"); todos.add("b")
        self.assertEqual([i["title"] for i in todos.all_items()], ["a", "b"])

if __name__ == "__main__":
    unittest.main()
