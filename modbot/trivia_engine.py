"""Pure logic for trivia: the questions, picking one for a day, and shuffling the answers (no Discord objects)."""

from __future__ import annotations

import random
from dataclasses import dataclass

DAY_SECONDS = 24 * 60 * 60
LETTERS = ("A", "B", "C", "D")
DAILY_PRIZE = 250
PLAY_PRIZE = 60
PLAY_COOLDOWN = 15 * 60
MAX_PRIZE = 1_000_000
DEFAULT_HOUR = 15  # UTC: mid-morning in the US
KEEP_DAYS = 14

# The streak of the question of the day: right answers to consecutive daily questions. Up to STREAK_FREE_DAYS in a
# row pays nothing extra; every day after that pays a little more than the day before, up to a cap.
STREAK_FREE_DAYS = 5
STREAK_COINS_STEP = 50
STREAK_XP_STEP = 25
STREAK_COINS_CAP = 1_000
STREAK_XP_CAP = 500

CATEGORIES = {
    "sci": "🔬 Science",
    "geo": "🌍 Geography",
    "his": "📜 History",
    "pop": "🎮 Games & movies",
    "ani": "🐾 Animals",
    "food": "🍽️ Food",
    "tech": "💻 Tech",
    "math": "🔢 Maths",
    "sport": "⚽ Sports",
    "gen": "💡 General",
}


@dataclass(frozen=True, slots=True)
class Question:
    key: str
    category: str
    text: str
    answer: str
    wrong: tuple[str, str, str]


_RAW: tuple[tuple[str, str, str, tuple[str, str, str]], ...] = (
    # science and space
    ("sci", "What is the chemical symbol for gold?", "Au", ("Ag", "Gd", "Go")),
    ("sci", "Which gas do plants take in from the air to make food?", "Carbon dioxide", ("Oxygen", "Nitrogen", "Hydrogen")),
    ("sci", "How many bones does an adult human body have?", "206", ("186", "226", "256")),
    ("sci", "What is the hardest natural substance on Earth?", "Diamond", ("Quartz", "Topaz", "Iron")),
    ("sci", "Which planet is called the Red Planet?", "Mars", ("Venus", "Mercury", "Jupiter")),
    ("sci", "What is the largest planet in our solar system?", "Jupiter", ("Saturn", "Neptune", "Earth")),
    ("sci", "At sea level, at what temperature in °C does water boil?", "100", ("90", "110", "120")),
    ("sci", "Which force keeps the planets in orbit around the Sun?", "Gravity", ("Magnetism", "Friction", "Static electricity")),
    ("sci", "Which blood cells carry oxygen around the body?", "Red blood cells", ("White blood cells", "Platelets", "Nerve cells")),
    ("sci", "What is the closest star to Earth?", "The Sun", ("Proxima Centauri", "Sirius", "Polaris")),
    ("sci", "How many planets are in our solar system?", "8", ("7", "9", "10")),
    ("sci", "Which gas makes up most of Earth's atmosphere?", "Nitrogen", ("Oxygen", "Carbon dioxide", "Argon")),
    ("sci", "About how far does light travel in one second?", "300,000 km", ("30,000 km", "3,000,000 km", "3,000 km")),
    ("sci", "Which organ pumps blood around the body?", "The heart", ("The liver", "The lungs", "The kidneys")),
    ("sci", "At what temperature in °F does water freeze?", "32", ("0", "12", "100")),
    ("sci", "Which planet is famous for its bright rings?", "Saturn", ("Mars", "Mercury", "Earth")),
    ("sci", "Which part of a plant takes in water from the soil?", "The roots", ("The leaves", "The petals", "The seeds")),
    ("sci", "What is the name of the galaxy that contains our solar system?", "The Milky Way", ("Andromeda", "Triangulum", "The Whirlpool")),
    ("sci", "Which planet is closest to the Sun?", "Mercury", ("Venus", "Earth", "Mars")),
    ("sci", "Which planet is the hottest in our solar system?", "Venus", ("Mercury", "Mars", "Jupiter")),
    ("sci", "Which planet has a giant storm called the Great Red Spot?", "Jupiter", ("Saturn", "Mars", "Neptune")),
    ("sci", "What is the largest organ of the human body?", "The skin", ("The liver", "The brain", "The stomach")),
    ("sci", "Which vitamin does your skin make when it is in the sunlight?", "Vitamin D", ("Vitamin C", "Vitamin B12", "Vitamin K")),
    ("sci", "Which metal is a liquid at normal room temperature?", "Mercury", ("Iron", "Copper", "Aluminium")),
    ("sci", "How many teeth does a typical adult have?", "32", ("28", "30", "36")),
    # geography
    ("geo", "What is the capital of Australia?", "Canberra", ("Sydney", "Melbourne", "Perth")),
    ("geo", "Which is the longest river in South America?", "The Amazon", ("The Orinoco", "The Paraná", "The Magdalena")),
    ("geo", "Which is the largest ocean on Earth?", "The Pacific", ("The Atlantic", "The Indian", "The Arctic")),
    ("geo", "What is the capital of Canada?", "Ottawa", ("Toronto", "Vancouver", "Montreal")),
    ("geo", "What is the capital of Japan?", "Tokyo", ("Kyoto", "Osaka", "Nagoya")),
    ("geo", "What is the smallest country in the world?", "Vatican City", ("Monaco", "San Marino", "Liechtenstein")),
    ("geo", "Which is the largest hot desert in the world?", "The Sahara", ("The Gobi", "The Kalahari", "The Arabian")),
    ("geo", "Which mountain is the tallest above sea level?", "Mount Everest", ("K2", "Kilimanjaro", "Denali")),
    ("geo", "Which river flows through Paris?", "The Seine", ("The Thames", "The Rhine", "The Danube")),
    ("geo", "What is the capital of Brazil?", "Brasília", ("Rio de Janeiro", "São Paulo", "Salvador")),
    ("geo", "Which country is shaped a bit like a boot?", "Italy", ("Spain", "Greece", "Portugal")),
    ("geo", "The Great Barrier Reef is off the coast of which country?", "Australia", ("Brazil", "Mexico", "Indonesia")),
    ("geo", "Which is the largest country in the world by area?", "Russia", ("Canada", "China", "The United States")),
    ("geo", "Which sea lies between Europe and Africa?", "The Mediterranean", ("The Caspian", "The Baltic", "The Red Sea")),
    ("geo", "In which city is the Colosseum?", "Rome", ("Athens", "Paris", "Madrid")),
    ("geo", "What is the capital of Spain?", "Madrid", ("Barcelona", "Lisbon", "Seville")),
    ("geo", "What is the capital of Germany?", "Berlin", ("Munich", "Hamburg", "Vienna")),
    ("geo", "The Eiffel Tower is in which city?", "Paris", ("London", "Rome", "Brussels")),
    ("geo", "Which is the smallest ocean?", "The Arctic", ("The Indian", "The Atlantic", "The Pacific")),
    ("geo", "Which language do most people in Brazil speak?", "Portuguese", ("Spanish", "English", "French")),
    ("geo", "Which country gave the Statue of Liberty to the United States?", "France", ("England", "Spain", "Italy")),
    # history
    ("his", "Who was the first President of the United States?", "George Washington", ("Thomas Jefferson", "Abraham Lincoln", "John Adams")),
    ("his", "In which year did World War II end?", "1945", ("1939", "1943", "1950")),
    ("his", "Which ancient people built the pyramids of Giza?", "The Egyptians", ("The Romans", "The Greeks", "The Vikings")),
    ("his", "Who painted the Mona Lisa?", "Leonardo da Vinci", ("Michelangelo", "Raphael", "Pablo Picasso")),
    ("his", "In which year did humans first land on the Moon?", "1969", ("1959", "1965", "1972")),
    ("his", "Who was the first person to walk on the Moon?", "Neil Armstrong", ("Buzz Aldrin", "Yuri Gagarin", "John Glenn")),
    ("his", "Which ship sank in 1912 after hitting an iceberg on its first voyage?", "The Titanic", ("The Lusitania", "The Mayflower", "The Britannic")),
    ("his", "Who wrote the play Romeo and Juliet?", "William Shakespeare", ("Charles Dickens", "Mark Twain", "Jane Austen")),
    ("his", "In which year did the Berlin Wall fall?", "1989", ("1961", "1975", "1991")),
    ("his", "Who was the British Prime Minister for most of World War II?", "Winston Churchill", ("Neville Chamberlain", "Clement Attlee", "Margaret Thatcher")),
    ("his", "Which explorer sailed across the Atlantic in 1492?", "Christopher Columbus", ("Marco Polo", "Ferdinand Magellan", "Vasco da Gama")),
    ("his", "In which country did the Renaissance begin?", "Italy", ("France", "England", "Germany")),
    # games, movies and books
    ("pop", "In Minecraft, which block do you use to build a Nether portal?", "Obsidian", ("Cobblestone", "Diamond block", "Bedrock")),
    ("pop", "Which character does Mario usually rescue?", "Princess Peach", ("Princess Zelda", "Samus", "Lara Croft")),
    ("pop", "Who do you play in The Legend of Zelda games?", "Link", ("Zelda", "Ganon", "Epona")),
    ("pop", "Which company makes the PlayStation?", "Sony", ("Microsoft", "Nintendo", "Sega")),
    ("pop", "What kind of Pokémon is Pikachu?", "Electric", ("Fire", "Water", "Grass")),
    ("pop", "Which Pokémon does Charmander evolve into?", "Charmeleon", ("Charizard", "Squirtle", "Ivysaur")),
    ("pop", "What is the name of the hobbit in the book The Hobbit?", "Bilbo Baggins", ("Frodo Baggins", "Samwise Gamgee", "Peregrin Took")),
    ("pop", "Which animated movie has a snowman called Olaf?", "Frozen", ("Moana", "Tangled", "Brave")),
    ("pop", "Who lives in a pineapple under the sea?", "SpongeBob SquarePants", ("Patrick Star", "Squidward", "Mr. Krabs")),
    ("pop", "Who wrote the Harry Potter books?", "J.K. Rowling", ("Roald Dahl", "J.R.R. Tolkien", "C.S. Lewis")),
    ("pop", "Who wrote Pride and Prejudice?", "Jane Austen", ("Emily Brontë", "Charles Dickens", "Louisa May Alcott")),
    ("pop", "What is the name of the toy cowboy in Toy Story?", "Woody", ("Buzz", "Rex", "Slinky")),
    ("pop", "What is Batman's home city called?", "Gotham City", ("Metropolis", "Star City", "Central City")),
    ("pop", "What is the name of Mario's brother?", "Luigi", ("Wario", "Toad", "Yoshi")),
    ("pop", "What does Sonic the Hedgehog collect?", "Rings", ("Coins", "Stars", "Mushrooms")),
    # animals
    ("ani", "What type of animal is a Komodo dragon?", "A lizard", ("A snake", "A crocodile", "A turtle")),
    ("ani", "What do you call a group of lions?", "A pride", ("A pack", "A herd", "A flock")),
    ("ani", "What is the largest animal on Earth?", "The blue whale", ("The African elephant", "The giraffe", "The great white shark")),
    ("ani", "How many legs does a spider have?", "8", ("6", "10", "12")),
    ("ani", "What is a baby kangaroo called?", "A joey", ("A cub", "A calf", "A pup")),
    ("ani", "Which bird is famous for copying human speech?", "The parrot", ("The penguin", "The eagle", "The owl")),
    ("ani", "Which mammal can truly fly?", "The bat", ("The flying squirrel", "The penguin", "The ostrich")),
    ("ani", "How many hearts does an octopus have?", "3", ("1", "2", "4")),
    ("ani", "What is the fastest land animal?", "The cheetah", ("The lion", "The horse", "The greyhound")),
    ("ani", "What do giant pandas mainly eat?", "Bamboo", ("Fish", "Berries", "Grass")),
    ("ani", "What is the tallest animal in the world?", "The giraffe", ("The elephant", "The ostrich", "The moose")),
    # food
    ("food", "Which fruit is the main ingredient of guacamole?", "Avocado", ("Mango", "Banana", "Papaya")),
    ("food", "What is the main ingredient of hummus?", "Chickpeas", ("Lentils", "Black beans", "Peas")),
    ("food", "Which nut is used to make marzipan?", "Almonds", ("Peanuts", "Walnuts", "Cashews")),
    # tech
    ("tech", "What does CPU stand for?", "Central Processing Unit", ("Computer Power Unit", "Central Program Utility", "Core Processing Utility")),
    ("tech", "What does HTTP stand for?", "Hypertext Transfer Protocol", ("Hyper Transfer Text Process", "Home Tool Transfer Protocol", "High Transmission Text Packet")),
    ("tech", "Which company makes the iPhone?", "Apple", ("Samsung", "Google", "Nokia")),
    ("tech", "What does USB stand for?", "Universal Serial Bus", ("United System Backup", "Ultra Speed Border", "Universal Signal Box")),
    ("tech", "How many bits are in one byte?", "8", ("4", "10", "16")),
    # maths
    ("math", "What is Pi, to two decimal places?", "3.14", ("3.12", "3.41", "3.16")),
    ("math", "What is 12 × 12?", "144", ("124", "122", "164")),
    ("math", "How many sides does a hexagon have?", "6", ("5", "7", "8")),
    ("math", "What is the square root of 81?", "9", ("8", "7", "11")),
    ("math", "How many degrees is a right angle?", "90", ("45", "60", "180")),
    ("math", "What is the smallest prime number?", "2", ("1", "3", "0")),
    ("math", "How many minutes are there in a day?", "1,440", ("1,240", "1,640", "2,400")),
    ("math", "What is the Roman numeral for 50?", "L", ("X", "C", "D")),
    # sports
    ("sport", "How many players of one team are on the field in soccer?", "11", ("9", "10", "12")),
    ("sport", "In which sport do you slam dunk?", "Basketball", ("Volleyball", "Tennis", "Baseball")),
    ("sport", "Which country hosted the 2016 Summer Olympics?", "Brazil", ("China", "The United Kingdom", "Japan")),
    ("sport", "How many rings are on the Olympic flag?", "5", ("4", "6", "7")),
    ("sport", "In chess, which piece moves in an L-shape?", "The knight", ("The bishop", "The rook", "The pawn")),
    ("sport", "How many squares are on a chess board?", "64", ("48", "56", "72")),
    # general
    ("gen", "How many strings does a standard guitar have?", "6", ("4", "5", "7")),
    ("gen", "How many keys does a standard piano have?", "88", ("76", "84", "96")),
    ("gen", "What is the currency of Japan?", "The yen", ("The won", "The yuan", "The ringgit")),
    ("gen", "How many days are there in a leap year?", "366", ("365", "364", "367")),
    ("gen", "Which colour do you get when you mix blue and yellow?", "Green", ("Purple", "Orange", "Brown")),
    ("gen", "How many strings does a violin have?", "4", ("3", "5", "6")),
    ("gen", "How many letters are in the English alphabet?", "26", ("24", "25", "28")),
)

QUESTIONS: tuple[Question, ...] = tuple(
    Question(f"q{number:03d}", category, text, answer, wrong) for number, (category, text, answer, wrong) in enumerate(_RAW, start=1)
)
QUESTIONS_BY_KEY = {question.key: question for question in QUESTIONS}


def day_number(now: float) -> int:
    return int(now // DAY_SECONDS)


def question_for_day(guild_id: int, day: int) -> Question:
    """Today's question for a server. Every question comes up once before any repeats; servers have their own order."""
    size = len(QUESTIONS)
    cycle, position = divmod(day, size)
    order = list(range(size))
    random.Random(f"trivia:{guild_id}:{cycle}").shuffle(order)
    return QUESTIONS[order[position]]


def random_question(rng: random.Random) -> Question:
    return rng.choice(QUESTIONS)


def choices_for(question: Question, rng: random.Random) -> list[str]:
    """The four answers in a shuffled order."""
    choices = [question.answer, *question.wrong]
    rng.shuffle(choices)
    return choices


def daily_choices(question: Question, guild_id: int, day: int) -> list[str]:
    return choices_for(question, random.Random(f"choices:{guild_id}:{day}:{question.key}"))


def is_correct(question: Question, choices: list[str], index: int) -> bool:
    return 0 <= index < len(choices) and choices[index] == question.answer


def button_label(index: int, choice: str) -> str:
    return f"{LETTERS[index]}. {choice}"[:80]


# --------------------------------------------------------------------------- streaks


def streak_bonus(streak: int) -> tuple[int, int]:
    """(extra coins, extra XP) for a right answer that makes the streak `streak` days: nothing up to 5, then one
    more step for every extra day (day 6: 50 coins and 25 XP, day 7: 100 and 50 …), never above the caps."""
    steps = max(0, streak - STREAK_FREE_DAYS)
    return min(steps * STREAK_COINS_STEP, STREAK_COINS_CAP), min(steps * STREAK_XP_STEP, STREAK_XP_CAP)


def streak_after(streak: int, last_day: int, previous_day: int | None, correct: bool) -> int:
    """The streak after answering the question of a new day.

    `last_day` is the day of the last question the member answered, `previous_day` the day of the question posted
    before this one (they are not always one day apart: a day the bot was off has no question, and nobody loses a
    streak over that). A wrong answer, or a question skipped in between, ends the streak."""
    if not correct:
        return 0
    if previous_day is not None and last_day == previous_day and streak > 0:
        return streak + 1
    return 1


def streak_alive(streak: int, last_day: int, latest_day: int | None, before_latest_day: int | None) -> int:
    """The streak to show: it is gone once a question was skipped or answered wrong.

    `latest_day` is the day of the newest question and `before_latest_day` the one before it. The member's streak
    stands if they answered the newest question, or the one before it (and can still answer the newest)."""
    if streak <= 0 or latest_day is None:
        return 0
    if last_day == latest_day:
        return streak
    return streak if before_latest_day is not None and last_day == before_latest_day else 0


def next_reward_text(streak: int) -> str:
    """What the next right answer would pay on top of the prize, in words (for /trivia streak)."""
    coins, xp = streak_bonus(streak + 1)
    if not coins and not xp:
        left = STREAK_FREE_DAYS + 1 - (streak + 1)
        return f"Streak bonuses start on day {STREAK_FREE_DAYS + 1}: {left} more right answer{'s' if left != 1 else ''} to go after the next one." if left else ""
    return f"The next right answer makes it **{streak + 1}** and pays **+{coins:,} coins and +{xp:,} XP** on top of the prize."
