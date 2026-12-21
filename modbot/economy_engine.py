"""Pure logic for the coin economy (no Discord objects, so it is easy to unit test).

Coins come from chatting (a bonus for every level you reach), /daily, /work, robbing and the casino.
Everything random takes a `random.Random`, so tests can control it.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

COIN = "🪙"
ECO_KEY = "economy"  # where the economy settings are stored (kv_config)

MAX_AMOUNT = 1_000_000_000  # no single command moves more than this


def coins(amount: int) -> str:
    return f"{COIN} {amount:,}"


# --------------------------------------------------------------------------- typing amounts


class AmountError(ValueError):
    """The text isn't a usable amount. The message is safe to show to the member."""


_AMOUNT = re.compile(r"^(\d+(?:\.\d+)?)\s*([kmb]?)$")
_SUFFIX = {"": 1, "k": 1_000, "m": 1_000_000, "b": 1_000_000_000}


def parse_amount(text: str, available: int, *, minimum: int = 1, maximum: int = MAX_AMOUNT) -> int:
    """Turn what a member typed into a whole number of coins they actually have.

    Understands 250, 1,000, 1.5k, 2m, 50%, half and all. Raises AmountError with a friendly message.
    """
    raw = (text or "").strip().lower().replace(",", "").replace("_", "").replace(" ", "")
    if not raw or len(raw) > 20:
        raise AmountError("Type an amount, like `250`, `1.5k`, `half` or `all`.")

    if raw in {"all", "max", "everything"}:
        value = min(available, maximum)  # "all" never goes over the biggest allowed amount
    elif raw == "half":
        value = min(available // 2, maximum)
    elif raw.endswith("%"):
        try:
            percent = float(raw[:-1])
        except ValueError:
            raise AmountError("Type an amount, like `250`, `1.5k`, `half` or `all`.") from None
        if not 0 < percent <= 100:
            raise AmountError("A percentage has to be between 1% and 100%.")
        value = min(int(available * percent / 100), maximum)
    else:
        match = _AMOUNT.match(raw)
        if match is None:
            raise AmountError("Type an amount, like `250`, `1.5k`, `half` or `all`.")
        value = int(float(match.group(1)) * _SUFFIX[match.group(2)])

    if available <= 0:
        raise AmountError("You don't have any coins there.")
    if value < minimum:
        raise AmountError(f"The smallest amount is {coins(minimum)}.")
    if value > maximum:
        raise AmountError(f"The biggest amount for this is {coins(maximum)}.")
    if value > available:
        raise AmountError(f"You only have {coins(available)} there.")
    return value


# --------------------------------------------------------------------------- levels make coins worth more


def level_multiplier(level: int) -> float:
    """+1% on every payout for each XP level: x1.00 at level 0 up to x2.00 at level 100."""
    return 1.0 + max(0, min(level, 100)) / 100


# --------------------------------------------------------------------------- /daily

DAILY_COOLDOWN = 20 * 60 * 60  # can be claimed again 20 hours later
STREAK_WINDOW = 48 * 60 * 60  # come back within 48 hours of the last claim to keep the streak
DAILY_BASE = 200
DAILY_STREAK_BONUS = 25  # extra coins for every day in a row
DAILY_STREAK_CAP = 30  # the bonus stops growing after this many days


def next_streak(previous_streak: int, last_daily: int, now: int) -> int:
    if previous_streak > 0 and last_daily and 0 <= now - last_daily <= STREAK_WINDOW:
        return previous_streak + 1
    return 1


def daily_reward(streak: int, level: int) -> int:
    bonus = DAILY_STREAK_BONUS * (min(max(streak, 1), DAILY_STREAK_CAP) - 1)
    return round((DAILY_BASE + bonus) * level_multiplier(level))


# --------------------------------------------------------------------------- /work

WORK_COOLDOWN = 30 * 60


@dataclass(frozen=True, slots=True)
class Job:
    key: str
    emoji: str
    name: str
    min_level: int  # XP level needed to take the job
    low: int
    high: int
    lines: tuple[str, ...]  # what happened; {pay} is replaced with the coins earned


JOBS: tuple[Job, ...] = (
    Job("pizza", "🍕", "Pizza Delivery", 0, 80, 180, (
        "You delivered a stack of pizzas before they went cold and earned {pay}.",
        "A customer tipped you for the speedy delivery. Total: {pay}.",
    )),
    Job("janitor", "🧹", "Janitor", 0, 70, 200, (
        "You mopped the whole floor, found a few coins under a vending machine and took home {pay}.",
        "The place has never been this clean. Your pay: {pay}.",
    )),
    Job("fisher", "🎣", "Fisherman", 5, 120, 300, (
        "You sold a great catch at the market for {pay}.",
        "The fish were biting today. You made {pay}.",
    )),
    Job("taxi", "🚕", "Taxi Driver", 10, 180, 420, (
        "You drove night-owls around town and collected {pay}.",
        "A long airport ride paid off with {pay}.",
    )),
    Job("chef", "🧑‍🍳", "Chef", 20, 300, 650, (
        "Your special sold out in an hour. Pay: {pay}.",
        "A food critic loved your dish, which earned you {pay}.",
    )),
    Job("coder", "💻", "Programmer", 30, 450, 950, (
        "You fixed a bug that only happened on Fridays. The client paid {pay}.",
        "Your app shipped on time and earned {pay}.",
    )),
    Job("streamer", "🎬", "Streamer", 40, 600, 1400, (
        "Your stream went viral for a while and the donations added up to {pay}.",
        "A raid brought in new viewers and {pay}.",
    )),
    Job("astronaut", "🚀", "Astronaut", 55, 900, 2200, (
        "You repaired a satellite and got a bonus of {pay}.",
        "A successful moon mission paid {pay}.",
    )),
    Job("scientist", "🧪", "Scientist", 70, 1400, 3200, (
        "Your experiment actually worked, and the grant paid {pay}.",
        "You discovered something shiny and earned {pay}.",
    )),
    Job("ceo", "🏛️", "CEO", 85, 2200, 5000, (
        "The shareholders were happy this quarter. Your bonus: {pay}.",
        "You signed a huge deal and took home {pay}.",
    )),
)

JOBS_BY_KEY = {job.key: job for job in JOBS}
LUCKY_CHANCE = 0.10  # one work shift in ten pays 50% extra
LUCKY_BONUS = 0.5


def unlocked_jobs(level: int) -> list[Job]:
    return [job for job in JOBS if job.min_level <= level]


@dataclass(frozen=True, slots=True)
class WorkResult:
    job: Job
    base: int  # the roll inside the job's range
    lucky: bool
    pay: int  # what the member receives, after the lucky bonus and their level bonus

    def story(self, rng: random.Random) -> str:
        return rng.choice(self.job.lines).format(pay=coins(self.pay))


def work(job: Job, level: int, rng: random.Random) -> WorkResult:
    base = rng.randint(job.low, job.high)
    lucky = rng.random() < LUCKY_CHANCE
    amount = base * (1 + LUCKY_BONUS) if lucky else base
    return WorkResult(job, base, lucky, round(amount * level_multiplier(level)))


# --------------------------------------------------------------------------- /crime
# Bigger pay than a job, but it can go wrong: a fine instead. It follows the best job the member could do, so it stays worth
# doing at every level, and over time it earns less than working does (a try an hour, against a shift every half hour).

CRIME_COOLDOWN = 60 * 60
CRIME_CHANCE = 0.6  # how often it works


@dataclass(frozen=True, slots=True)
class Crime:
    emoji: str
    name: str
    win: str  # {amount} is replaced
    lose: str


CRIMES: tuple[Crime, ...] = (
    Crime("🚲", "Borrowed bicycle", "You “borrowed” a bicycle and sold it for {amount}.",
          "The bicycle had a tracker. The fine is {amount}."),
    Crime("🎫", "Fake tickets", "Your home-printed concert tickets sold out and made {amount}.",
          "The doorman spotted the spelling mistake. You paid a fine of {amount}."),
    Crime("🍪", "Cookie heist", "You raided the royal cookie jar and fenced the crumbs for {amount}.",
          "Caught with crumbs on your shirt. The fine is {amount}."),
    Crime("🐟", "Night fishing", "You fished the mayor's private pond and sold the catch for {amount}.",
          "The mayor's goose raised the alarm. You were fined {amount}."),
    Crime("🎩", "Three-card trick", "Your street card game fooled a whole crowd: {amount}.",
          "An officer was in the crowd. That's a fine of {amount}."),
    Crime("📦", "Mystery parcels", "You sold boxes of “mystery goods” for {amount}.",
          "Somebody opened a box in front of you. Refunds and fines: {amount}."),
)


@dataclass(frozen=True, slots=True)
class CrimeResult:
    crime: Crime
    success: bool
    amount: int  # won, or the fine


def crime(level: int, rng: random.Random) -> CrimeResult:
    jobs = unlocked_jobs(level)
    best = max(job.min_level for job in jobs)
    tier = [job for job in jobs if job.min_level == best]
    low, high = min(job.low for job in tier), max(job.high for job in tier)
    success = rng.random() < CRIME_CHANCE
    base = rng.randint(low * 2, high * 3) if success else rng.randint(low, high * 3 // 2)
    return CrimeResult(rng.choice(CRIMES), success, round(base * level_multiplier(level)))


# --------------------------------------------------------------------------- the weekly lottery

LOTTERY_KEY = "lottery"  # {"on": bool, "price": int, "next_draw": unix time}
LOTTERY_PRICE = 100
LOTTERY_MOST_TICKETS = 50  # per member and draw
LOTTERY_MIN_PLAYERS = 2  # with fewer, the tickets wait for the next week
LOTTERY_WEEKDAY, LOTTERY_HOUR = 6, 20  # Sunday, 8 in the evening, by the clock of the computer the bot runs on


def next_draw(now: float) -> int:
    local = datetime.fromtimestamp(now)
    target = local.replace(hour=LOTTERY_HOUR, minute=0, second=0, microsecond=0)
    target += timedelta(days=(LOTTERY_WEEKDAY - local.weekday()) % 7)
    if target <= local:
        target += timedelta(days=7)
    return int(target.timestamp())


def pick_winner(entries: list[tuple[int, int]], rng: random.Random) -> int:
    """`entries` is [(user id, tickets)]: every ticket has the same chance."""
    return rng.choices([user for user, _ in entries], weights=[tickets for _, tickets in entries])[0]


# --------------------------------------------------------------------------- bank interest

INTEREST_KEY = "interest"  # {"percent": int, "cap": int, "day": "YYYY-MM-DD" it was last paid}
INTEREST_PERCENT = 1  # a day
INTEREST_CAP = 1000  # the most one member gets in a day
INTEREST_MAX_PERCENT = 10


def interest_text(percent: int, cap: int) -> str:
    return f"{percent}% a day (up to {coins(cap)})" if percent else "off"


# --------------------------------------------------------------------------- /casino rob

ROB_COOLDOWN = 60 * 60  # one robbery attempt an hour, whoever or wherever
ROBBED_PROTECTION = 30 * 60  # someone who was just robbed can't be robbed again for 30 minutes


@dataclass(frozen=True, slots=True)
class Place:
    key: str
    emoji: str
    name: str
    chance: float  # chance the robbery works, 0-1
    low: int
    high: int  # loot when it works
    fine_low: int
    fine_high: int  # what you pay when you get caught
    win_lines: tuple[str, ...]
    lose_lines: tuple[str, ...]

    @property
    def needs(self) -> int:
        """You need at least this much in your wallet to try, so there is always something to fine."""
        return self.fine_high

    @property
    def chance_percent(self) -> int:
        return round(self.chance * 100)


PLACES: tuple[Place, ...] = (
    Place("store", "🏪", "Corner Store", 0.65, 150, 450, 100, 250,
          ("You grabbed the cash from the till and slipped out with {amount}.",),
          ("The owner had a baseball bat. You paid {amount} in fines.",)),
    Place("atm", "🏧", "ATM", 0.55, 300, 900, 200, 500,
          ("You cracked the machine open and took {amount}.",),
          ("An alarm went off. Fined {amount}.",)),
    Place("jewelry", "💎", "Jewelry Shop", 0.40, 800, 2500, 500, 1200,
          ("You swapped the display for fakes and walked away with {amount}.",),
          ("The glass was thicker than it looked. You were fined {amount}.",)),
    Place("bank", "🏦", "Bank", 0.30, 4000, 10000, 1500, 3000,
          ("The vault door swung open. You escaped with {amount}!",),
          ("The police were waiting outside. Bail cost {amount}.",)),
    Place("casino", "🎰", "Casino Vault", 0.20, 20000, 45000, 6000, 10000,
          ("Ocean's Eleven would be proud. You got away with {amount}!!",),
          ("Security spotted you instantly. The fine: {amount}.",)),
)

PLACES_BY_KEY = {place.key: place for place in PLACES}

ROB_PLAYER_CHANCE = 0.45
ROB_PLAYER_MIN_VICTIM = 200  # not worth robbing someone with less in their wallet
ROB_PLAYER_MIN_ROBBER = 300  # you need something to lose
ROB_STEAL_RANGE = (0.10, 0.30)  # a successful robbery takes this share of the victim's wallet
ROB_STEAL_CAP = 25_000
ROB_FINE_RANGE = (0.15, 0.30)  # failing costs this share of the robber's wallet, and it goes to the victim
ROB_FINE_MIN = 100


@dataclass(frozen=True, slots=True)
class RobOutcome:
    success: bool
    amount: int  # coins gained when success, coins lost when not


def rob_place(place: Place, rng: random.Random) -> RobOutcome:
    if rng.random() < place.chance:
        return RobOutcome(True, rng.randint(place.low, place.high))
    return RobOutcome(False, rng.randint(place.fine_low, place.fine_high))


def rob_player_problem(victim_wallet: int, robber_wallet: int) -> str | None:
    if robber_wallet < ROB_PLAYER_MIN_ROBBER:
        return f"You need at least {coins(ROB_PLAYER_MIN_ROBBER)} in your wallet to try, so you can pay the fine if you're caught."
    if victim_wallet < ROB_PLAYER_MIN_VICTIM:
        return f"They only have {coins(victim_wallet)} in their wallet. It's not worth the risk."
    return None


def rob_player(victim_wallet: int, robber_wallet: int, rng: random.Random) -> RobOutcome:
    if rng.random() < ROB_PLAYER_CHANCE:
        share = rng.uniform(*ROB_STEAL_RANGE)
        return RobOutcome(True, max(1, min(ROB_STEAL_CAP, int(victim_wallet * share), victim_wallet)))
    share = rng.uniform(*ROB_FINE_RANGE)
    return RobOutcome(False, min(robber_wallet, max(ROB_FINE_MIN, int(robber_wallet * share))))
