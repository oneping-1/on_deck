"""
Description: This module is the main module for the scoreboard. It
connects all the other modules together and starts the scoreboard.
The scoreboard is split into two modes: overview and gamecast. The
overview mode shows all the games in a small format. The gamecast
mode shows the current game in a large format. The scoreboard will
listen for messages from the redis server and update the data based
on the message received. The scoreboard will also listen for changes
in the mode and brightness and update the display based on the
changes.
"""
import os
from typing import Union, List
import json
import threading
import time
import math
import redis
import os
import datetime

from on_deck.display_manager import DisplayManager
from on_deck.overview import Overview
from on_deck.gamecast import Gamecast
from on_deck.matrix_loader import RGBMatrixOptions
from on_deck.emulator_checker import is_emulator
from on_deck.colors import Colors
from on_deck.fonts import Fonts

brightness_dict_2pwm = {0: 0, 1: 60, 2: 80, 3: 90}
brightness_dict_3pwm = {0: 0, 1: 42, 2: 58, 3: 68, 4: 77, 5: 84, 6: 90, 7: 95}
# brightness_dict = {i: i for i in range(256)}
brightness_dict = brightness_dict_3pwm

REDIS_IP = os.environ.get('REDIS_HOST', 'redis')
REDIS_IP = '10.0.1.10'

def get_options() -> RGBMatrixOptions:
    """
    Returns the RGBMatrixOptions object based on the platform.

    Returns:
        RGBMatrixOptions: RGBMatrixOptions object
    """
    options = RGBMatrixOptions()

    if is_emulator() is True:
        options.cols = int(384)
        options.rows = int(256)
    else:
        options.cols = 128
        options.rows = 64
        options.pixel_mapper_config = 'V-mapper'
        options.chain_length = 4
        options.parallel = 3
        options.disable_hardware_pulsing = True
        options.pwm_bits = 4
        options.pwm_bits = 4
        options.gpio_slowdown = 4
        options.pwm_dither_bits = 2
        options.pwm_lsb_nanoseconds = 130

    return options


def recursive_update(d: dict, u: dict, path: tuple = ()) -> dict:
    """Apply a nested dictionary patch to an existing dictionary."""

    if not isinstance(d, dict):
        d = {}

    for key, value in u.items():
        current_path = path + (key,)

        # Within pitch_counts, None means the pitch type disappeared
        # from the current pitcher's repertoire.
        if path == ("pitch_counts",) and value is None:
            d.pop(key, None)
            continue

        if isinstance(value, dict):
            existing = d.get(key)

            if not isinstance(existing, dict):
                existing = {}

            d[key] = recursive_update(
                existing,
                value,
                current_path,
            )
        else:
            d[key] = value

    return d

def time_delta_strftime(delay: int) -> str:
    """
    Prints delay seconds in a format to the strftime("%I:%M:%S")
    to match current time and delay time

    Args:
        delay (int): Delay in seconds

    Returns:
        str: Formatted time string
    """
    hours = math.floor(delay / 3600)
    minutes = math.floor((delay - hours * 3600) / 60)
    seconds = delay - hours * 3600 - minutes * 60

    if hours == 0 and minutes == 0:
        return f'      {seconds:2}'
    if hours == 0:
        return f'   {minutes:2}:{seconds:02}'
    return f'{hours:2}:{minutes:02}:{seconds:02}'


class TimeHandler:
    """
    Handles all the logic to print the time on the scoreboard. The time
    is the delay time for the current game. This class will listen for
    messages from the redis server and update the time based on the
    message received.
    """
    def __init__(self, display_manager: DisplayManager, overview: Overview, gamecast: Gamecast):
        self.display_manager = display_manager
        self.overview = overview
        self.gamecast = gamecast

        self.redis = redis.Redis(REDIS_IP, port=6379, db=0, decode_responses=True)

    def start(self):
        """
        Continuously prints the time on the scoreboard. The time is the
        delay time for the current game. This function will print the
        time and then wait 100ms before printing the time again
        """

        previous_time = None
        while True:
            mode = self.redis.get('mode')
            current_time = int(time.time())
            if current_time != previous_time:
                previous_time = current_time
                delay = int(self.redis.get('delay'))

                current_time = datetime.datetime.now()
                delay_delta = datetime.timedelta(seconds=delay)
                delay_time = current_time - delay_delta

                current_time = current_time.strftime('%I:%M:%S')
                delay_date = delay_time.isoformat()[0:10]
                delay_time = delay_time.strftime('%I:%M:%S')
                delay_pretty = time_delta_strftime(delay)

                # gets rid of leading 0
                # but centers it like the 0 is still there
                if current_time[0] == '0':
                    current_time = ' ' + current_time[1:]
                if delay_time[0] == '0':
                    delay_time = ' ' + delay_time[1:]

                if mode == 'overview':
                    self.overview.print_time(delay_date, delay_time, delay_pretty, 17)
                if mode == 'gamecast':
                    self.gamecast.print_time(delay_date, delay_time, delay)
            # time.sleep(0.1)


class GamecastHandler:
    """
    Handles all the logic for the gamecast data for the scoreboard. The
    gamecast data is the large display that shows all the stats for the
    current game. This class will listen for messages from the redis
    server and update the gamecast data based on the message received.
    """
    def __init__(self, display_manager: DisplayManager, gamecast: Gamecast):
        self.display_manager = display_manager
        self.game: dict = None

        self.redis = redis.Redis(REDIS_IP, port=6379, db=0, decode_responses=True)
        self.pubsub = self.redis.pubsub()
        self.pubsub.subscribe('gamecast')
        self.pubsub.subscribe('brightness')
        self.pubsub.subscribe('gamecast_id')
        self.pubsub.subscribe('mode')
        self.pubsub.subscribe('gamecast_reset')
        self.pubsub.subscribe('init')
        self.pubsub.subscribe('delay')

        try:
            brightness = int(self.redis.get('brightness'))
        except TypeError:
            brightness = 3

        self.display_manager.set_brightness(brightness_dict[brightness])

        self.gamecast: Gamecast = gamecast
        self.gamecast_game: dict = None

    def load_gamecast(self) -> dict:
        """
        Loads the gamecast data from the redis server.

        Returns:
            dict: The gamecast game data
        """
        game = self.redis.get('gamecast')
        game = json.loads(game)
        self.gamecast_game = game
        return game

    def change_settings(self, message: dict):
        """
        Changes the settings based on the message received from the
        pubsub listener. The settings that can be changed are the mode
        and the brightness. This function will also call the appropriate
        function to print the correct data based on the mode to achieve
        maximum speed.

        Args:
            message (dict): Message received from the pubsub listener
        """
        channel = message['channel']

        # get new data anyway when settings is loaded. despite inputs
        print('waiting')
        time.sleep(1) # delay to let fetcher update gamecast
        new_data = self.redis.get('gamecast')
        new_data = json.loads(new_data)
        self.gamecast_game = new_data

        if channel == 'brightness':
            brightness = int(message['data'])
            self.display_manager.set_brightness(brightness_dict[brightness])

        mode = self.redis.get('mode')
        if channel == 'mode':
            mode = message['data']

        if mode == 'gamecast':
            self.display_manager.clear_section(129, 0, 384, 256)
            self.gamecast.print_game(self.gamecast_game)
            print('gamecast reloaded')

    def update_gamecast(self) -> Union[bool, dict]:
        """
        Updates the gamecast data based on the message received from the
        pubsub listener. This function will only update the gamecast data
        if the message is a gamecast message. If the message is not a
        gamecast message, the function will return False.

        Returns:
            Union[bool, dict]: The new data received from the pubsub
                or False if the message is not a gamecast message
        """
        message = self.pubsub.get_message(timeout=5)

        if not message:
            return False

        if message['type'] != 'message':
            return False

        settings_channels = ('gamecast_id', 'brightness', 'mode', 'delay',
            'gamecast_reset', 'init')

        if message['channel'] in settings_channels:
            print('changing settings')
            self.change_settings(message)
            return False

        new_data = json.loads(message['data'])
        # print(f'{new_data=}\n')
        if new_data == {}:
            return False

        self.gamecast_game = recursive_update(self.gamecast_game, new_data)
        return new_data

    def print_gamecast_game(self) -> bool:
        """
        Prints the current gamecast game. This function will only print
        the game if the mode is gamecast.

        Returns:
            bool: True if the game was printed, False otherwise
        """
        new_data = self.update_gamecast()

        if new_data is False:
            return False

        mode = self.redis.get('mode')
        if mode != 'gamecast':
            return False

        self.gamecast.print_game(self.gamecast_game)
        return True

    def start(self):
        """
        Starts the gamecast handler. This function will load the gamecast
        data from the redis server, print the gamecast game, and then
        wait for new data to be received. If new data is received, the
        gamecast game will be updated and printed. This function will
        continue to wait for new data until the mode is changed.
        """
        game = self.load_gamecast()
        mode = self.redis.get('mode')
        time.sleep(1) # i think overview clears the screen after gamecast loads
        if mode == 'gamecast':
            self.gamecast.print_game(game)

        while True:
            self.print_gamecast_game()


class OverviewHandler:
    """
    Handles all the logic for the overview data for the scoreboard. The
    overview data is the small display that just shows scores, inning,
    bases, and outs.
    """
    def __init__(self, display_manager: DisplayManager, overview: Overview):
        self.display_manager = display_manager
        self.overview = overview

        self.redis = redis.Redis(REDIS_IP, port=6379, db=0, decode_responses=True)
        self.pubsub = self.redis.pubsub()
        self.pubsub.subscribe('brightness')
        self.pubsub.subscribe('mode')
        self.pubsub.subscribe('init')

        self.games: List[dict] = []

        self._page: int = None


    def _initialize_games(self):
        num_games = int(self.redis.get('num_games'))
        self.games = []

        self.display_manager.clear_section(0, 0, 384, 256)
        self.display_manager.swap_frame()

        for i in range(num_games):
            self.pubsub.subscribe(f'{i}')
            game = self.redis.get(f'{i}')
            game = json.loads(game)
            self.games.append(game)


    def print_overview(self):
        """
        Prints all the games in the overview mode. It prints all games
        in three columns. This function only needs to be called when the
        mode is changed. When new data is received, the pubsub_listener
        function will update the data.
        """
        num_games = len(self.games)

        for i in range(num_games):
            self.overview.print_game(self.games[i], i)


    def print_gamecast_page(self):
        """
        Prints the current page of games in the gamecast mode. It prints
        all games in one columns. This function can be called anytime
        and will only print the current page of games.
        """
        self.display_manager.clear_section(0, 0, 128, 256)
        for i in range(6):
            game = self._page * 6 + i
            if game >= len(self.games):
                return
            self.overview.print_game(self.games[game], i)
        self.display_manager.swap_frame()


    def print_winter_arc(self):

        quotes = [
            # ["You can't do everything, but you can do", "anything"],
            ["It won't happen overnight, but if you quit", "it won't happen at all"],
            ["Focus on improving, not proving", ""],
            ["A negative mind will never give you a", "positive life"],
            # ["It's not what your capable of, its what", "your willing to do"],
            ["Don't put up a zero", ""],
            ["It's delusional until it works", ""]
        ]

        row = 1.5
        row_height = 12

        for s in quotes:
            s1, s2 = s
            self.display_manager.draw_text(Fonts.ter_u14b, 10, row_height*row, Colors.yellow, s1)
            row += 1

            if s2:
                self.display_manager.draw_text(Fonts.ter_u14b, 10, row_height*row, Colors.yellow, s2)
                row += 1

            row += 1.4


    def print_gamecast_pages(self):
        """
        Cycles through all the pages of games when in the gamecast mode.
        The iterator is stored in the self._page variable. This function
        will only print the current page of games and will wait 5 seconds
        """
        page_colors = [
            Colors.red,
            Colors.green,
            Colors.blue,
            Colors.yellow,
            Colors.magenta,
            Colors.cyan,
        ]
        num_games = len(self.games)
        num_pages = math.ceil(num_games / 6)

        for self._page in range(num_pages):
            mode = self.redis.get('mode')
            if mode != 'gamecast':
                return
            self.print_gamecast_page()
            self.display_manager.draw_pixel(129, 0, page_colors[self._page])
            time.sleep(5)


    def change_settings(self, message: dict):
        """
        Changes the settings based on the message received from the
        pubsub listener. The settings that can be changed are the mode
        and the brightness. This function will also call the appropriate
        function to print the correct data based on the mode to achieve
        maximum speed.

        Args:
            message (dict): Message received from the pubsub listener
        """
        channel = message['channel']

        if channel == 'mode':
            if message['data'] == 'overview':
                self.display_manager.clear_section(0, 0, 384, 256)
            elif message['data'] == 'gamecast':
                self.display_manager.clear_section(0, 0, 128, 256)
            self._page = 0

        if channel == 'brightness':
            x = int(message['data'])
            self.display_manager.set_brightness(brightness_dict[x])

        if channel == 'init':
            self._initialize_games()

        mode = self.redis.get('mode')
        if mode == 'overview':
            self.print_overview()
        elif mode == 'gamecast':
            self.print_gamecast_page()


    def pubsub_listener(self):
        """
        Listens for messages from the pubsub and updates the games
        based on the message received.
        """
        message = self.pubsub.get_message(timeout=5)

        if not message:
            return

        if message['type'] != 'message':
            return

        if message['channel'] in ('mode', 'brightness', 'init'):
            self.change_settings(message)
            return

        # print(f'{message=}\n')

        game_id = int(message['channel'])
        new_data = message['data']
        new_data = json.loads(new_data)
        self.games[game_id] = recursive_update(self.games[game_id], new_data)

        mode = self.redis.get('mode')
        if mode == 'overview':
            self.overview.print_game(self.games[game_id], game_id)
        elif mode == 'gamecast':
            page = math.floor(game_id / 6)
            if page == self._page:
                self.overview.print_game(self.games[game_id], game_id % 6)


    def pubsub_thread(self):
        """
        Starts the pubsub listener thread that listens for messages
        from the redis server and updates the games based on the
        message received.
        """
        while True:
            self.pubsub_listener()


    def start(self):
        """
        Starts the overview handler. This function will initialize the
        games, print the overview, start the pubsub listener thread, and
        then print the gamecast pages.
        """
        self._initialize_games()
        self.display_manager.clear_section(0, 0, 128, 256)

        num_games = int(self.redis.get('num_games'))
        if (0 == num_games):
            self.print_winter_arc()

        mode = self.redis.get('mode')
        if mode == 'overview':
            self.print_overview()

        threading.Thread(target=self.pubsub_thread, daemon=True).start()
        while True:
            self.print_gamecast_pages()


class Scoreboard:
    """
    Main class that connects all the aspects of the scoreboard together.
    """
    def __init__(self):
        self.display_manager = DisplayManager(get_options())

        self.overview = Overview(self.display_manager)
        self.gamecast = Gamecast(self.display_manager)

        self.time_handler = TimeHandler(self.display_manager, self.overview, self.gamecast)
        self.overview_handler = OverviewHandler(self.display_manager, self.overview)
        self.gamecast_handler = GamecastHandler(self.display_manager, self.gamecast)


    def start(self):
        """
        Starts all the scoreboard elements in separate threads.
        """

        threading.Thread(target=self.overview_handler.start, daemon=True).start()
        threading.Thread(target=self.gamecast_handler.start, daemon=True).start()

        # Easy main thread that runs continuously
        self.time_handler.start()


if __name__ == '__main__':
    scoreboard = Scoreboard()
    scoreboard.start()
