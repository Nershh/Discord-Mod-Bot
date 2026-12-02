import random
import re
import unittest

from modbot import trivia_engine as engine
from modbot.trivia_engine import QUESTIONS


class QuestionBankTests(unittest.TestCase):
    def test_there_are_plenty_of_questions(self):
        self.assertGreaterEqual(len(QUESTIONS), 100)

    def test_keys_and_texts_are_unique(self):
        self.assertEqual(len({q.key for q in QUESTIONS}), len(QUESTIONS))
        self.assertEqual(len({q.text.casefold() for q in QUESTIONS}), len(QUESTIONS))

    def test_every_question_is_well_formed(self):
        for question in QUESTIONS:
            self.assertIn(question.category, engine.CATEGORIES, question.key)
            self.assertTrue(question.text.endswith("?"), question.key)
            self.assertLessEqual(len(question.text), 200, question.key)
            options = [question.answer, *question.wrong]
            self.assertEqual(len({o.casefold() for o in options}), 4, (question.key, options))
            for option in options:
                self.assertTrue(option.strip(), question.key)
                self.assertLessEqual(len(engine.button_label(0, option)), 80, question.key)

    def test_no_answer_is_given_away_in_the_question(self):
        for question in QUESTIONS:
            answer = question.answer.casefold().removeprefix("the ").removeprefix("a ")
            self.assertIsNone(re.search(r"\b" + re.escape(answer) + r"\b", question.text.casefold()), question.key)

    def test_every_category_is_used(self):
        self.assertEqual({q.category for q in QUESTIONS}, set(engine.CATEGORIES))

    def test_known_answers_are_still_right(self):
        # Spot checks that guard against a typo while editing the list.
        by_text = {q.text: q.answer for q in QUESTIONS}
        self.assertEqual(by_text["What is the chemical symbol for gold?"], "Au")
        self.assertEqual(by_text["What is the capital of Australia?"], "Canberra")
        self.assertEqual(by_text["How many bones does an adult human body have?"], "206")
        self.assertEqual(by_text["What is 12 × 12?"], "144")
        self.assertEqual(by_text["In which year did World War II end?"], "1945")
        self.assertEqual(by_text["How many minutes are there in a day?"], "1,440")
        self.assertEqual(by_text["How many keys does a standard piano have?"], "88")


class DailyQuestionTests(unittest.TestCase):
    def test_same_server_and_day_same_question(self):
        self.assertEqual(engine.question_for_day(5, 100), engine.question_for_day(5, 100))

    def test_every_question_comes_up_once_per_cycle(self):
        size = len(QUESTIONS)
        seen = [engine.question_for_day(5, day).key for day in range(size)]
        self.assertEqual(len(set(seen)), size)
        again = [engine.question_for_day(5, day).key for day in range(size, 2 * size)]
        self.assertEqual(len(set(again)), size)
        self.assertNotEqual(seen, again)

    def test_servers_have_their_own_order(self):
        a = [engine.question_for_day(1, day).key for day in range(20)]
        b = [engine.question_for_day(2, day).key for day in range(20)]
        self.assertNotEqual(a, b)

    def test_choices_are_stable_for_a_day_and_hold_all_four_answers(self):
        question = QUESTIONS[0]
        first = engine.daily_choices(question, 1, 10)
        self.assertEqual(first, engine.daily_choices(question, 1, 10))
        self.assertEqual(sorted(first), sorted([question.answer, *question.wrong]))

    def test_the_right_answer_is_not_always_in_the_same_place(self):
        positions = {engine.daily_choices(question, 1, 10).index(question.answer) for question in QUESTIONS}
        self.assertEqual(positions, {0, 1, 2, 3})

    def test_random_choices_follow_the_generator(self):
        question = QUESTIONS[3]
        self.assertEqual(engine.choices_for(question, random.Random(1)), engine.choices_for(question, random.Random(1)))


class AnswerTests(unittest.TestCase):
    def test_is_correct(self):
        question = QUESTIONS[0]
        choices = [question.wrong[0], question.answer, question.wrong[1], question.wrong[2]]
        self.assertTrue(engine.is_correct(question, choices, 1))
        self.assertFalse(engine.is_correct(question, choices, 0))
        self.assertFalse(engine.is_correct(question, choices, 4))
        self.assertFalse(engine.is_correct(question, choices, -1))

    def test_labels(self):
        self.assertEqual(engine.button_label(2, "Paris"), "C. Paris")

    def test_day_number(self):
        self.assertEqual(engine.day_number(86400 * 3 + 5), 3)


if __name__ == "__main__":
    unittest.main()
