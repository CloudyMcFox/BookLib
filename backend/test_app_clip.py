import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault(
    "SECRET_KEY",
    "test-only-secret-key-with-more-than-32-characters",
)
_database = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_database.close()
os.environ["BOOKLIB_DB"] = _database.name
os.environ["GUEST_ACCESS_ENABLED"] = "true"

from backend.app import main


def tearDownModule():
    # Once for the module: every test class shares this database.
    main.conn.close()
    os.unlink(_database.name)


class AppClipCheckoutTests(unittest.TestCase):
    def setUp(self):
        main.conn.execute("DELETE FROM books")
        main.conn.commit()

    def test_isbn_10_and_13_are_equivalent(self):
        self.assertEqual(
            main.isbn_equivalents("0-306-40615-2"),
            {"0306406152", "9780306406157"},
        )
        self.assertEqual(
            main.isbn_equivalents("9780306406157"),
            {"0306406152", "9780306406157"},
        )
        self.assertEqual(main.isbn_equivalents("0306406153"), set())
        self.assertEqual(main.isbn_equivalents("9780306406158"), set())

    def test_missing_isbn_placeholder_is_not_used_for_duplicate_matching(self):
        self.assertIsNone(main.duplicate_isbn("0000000000"))
        self.assertIsNone(main.duplicate_isbn("000-000-000-0"))
        self.assertEqual(main.duplicate_isbn("0-306-40615-2"), "0306406152")

        user = {"username": "test", "role": main.ROLE_ADMIN}
        main.add_book(
            main.Book(
                title="First unnumbered book",
                author="First Author",
                isbn="0000000000",
                format="Other",
            ),
            main.BackgroundTasks(),
            current_user=user,
        )
        main.add_book(
            main.Book(
                title="Second unnumbered book",
                author="Second Author",
                isbn="000-000-000-0",
                format="Other",
            ),
            main.BackgroundTasks(),
            current_user=user,
        )

        books = main.list_books(current_user=user)
        self.assertEqual([book.copy_count for book in books], [1, 1])
        self.assertEqual(main.matching_edition_ids(books[0].id), [books[0].id])

    def test_catalogue_title_case_keeps_small_words_lowercase(self):
        self.assertEqual(
            main.catalogue_title_case("Sunset of the sabertooth"),
            "Sunset of the Sabertooth",
        )
        self.assertEqual(
            main.catalogue_title_case("the lion, the witch and the wardrobe"),
            "The Lion, the Witch and the Wardrobe",
        )
        self.assertEqual(
            main.catalogue_title_case("journey to iPhone island: rise of NASA"),
            "Journey to iPhone Island: Rise of NASA",
        )

    def test_catalogue_name_case_preserves_name_particles_and_custom_case(self):
        self.assertEqual(
            main.catalogue_name_case("mary pope osborne"),
            "Mary Pope Osborne",
        )
        self.assertEqual(
            main.catalogue_name_case("alexandre dumas de la cruz"),
            "Alexandre Dumas de la Cruz",
        )
        self.assertEqual(main.catalogue_name_case("sean o'brien"), "Sean O'Brien")
        self.assertEqual(main.catalogue_name_case("Maggie O'Farrell"), "Maggie O'Farrell")

    def test_manual_metadata_casing_is_preserved(self):
        added = main.add_book(
            main.Book(
                title="manually cased title",
                author="e. e. cummings",
                isbn="123456789X",
                format="Other",
                series="my manually cased saga",
            ),
            main.BackgroundTasks(),
            current_user={"username": "test", "role": main.ROLE_ADMIN},
        )

        self.assertEqual(added.title, "manually cased title")
        self.assertEqual(added.author, "e. e. cummings")
        self.assertEqual(added.series, "my manually cased saga")

    def test_duplicate_filter_groups_repeated_isbns_and_ignores_placeholder(self):
        main.conn.executemany(
            "INSERT INTO books (title, author, isbn) VALUES (?, ?, ?)",
            [
                ("Zulu copy", "Author", "978-1-23456-789-7"),
                ("Unrelated", "Author", "9781111111113"),
                ("Alpha copy", "Author", "9781234567897"),
                ("Missing one", "Author", "0000000000"),
                ("Missing two", "Author", "000-000-000-0"),
                ("Second group A", "Author", "9782222222226"),
                ("Second group B", "Author", "9782222222226"),
            ],
        )
        main.conn.commit()

        books = main.list_books(
            duplicates_only=True,
            sort="title",
            dir="asc",
            current_user={"username": "test", "role": main.ROLE_ADMIN},
        )

        self.assertEqual(
            [main.duplicate_isbn(book.isbn) for book in books],
            ["9781234567897", "9781234567897", "9782222222226", "9782222222226"],
        )
        self.assertEqual([book.copy_count for book in books], [2, 2, 2, 2])

    def test_duplicate_book_copies_metadata_but_not_checkout(self):
        main.conn.execute(
            """INSERT INTO books
               (title, author, isbn, notes, format, series, series_index,
                description, cover, cover_mime, created_at, shelf_id,
                shelf_column, shelf_row, borrower_name, checked_out_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "Copy me", "An Author", "9781234567897", "A note", "Hardcover",
                "A Series", 2, "A description", b"cover bytes", "image/jpeg",
                "2026-01-01T00:00:00Z", 1, 2, 3, "Reader",
                "2026-09-01T00:00:00Z",
            ),
        )
        source_id = main.conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        main.conn.execute("INSERT INTO tags (name) VALUES (?)", ("Adventure",))
        tag_id = main.conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        main.conn.execute(
            "INSERT INTO book_tags (book_id, tag_id) VALUES (?, ?)",
            (source_id, tag_id),
        )
        main.conn.commit()

        duplicate = main.duplicate_book(
            source_id,
            current_user={"username": "test", "role": main.ROLE_ADMIN},
        )
        stored = main.conn.execute(
            "SELECT * FROM books WHERE id=?", (duplicate.id,)
        ).fetchone()

        self.assertNotEqual(duplicate.id, source_id)
        self.assertEqual(duplicate.title, "Copy me")
        self.assertEqual(duplicate.tags, ["Adventure"])
        self.assertEqual(duplicate.copy_count, 2)
        self.assertEqual(stored["cover"], b"cover bytes")
        self.assertEqual((stored["shelf_id"], stored["shelf_column"], stored["shelf_row"]), (1, 2, 3))
        self.assertIsNone(stored["borrower_name"])
        self.assertIsNone(stored["checked_out_at"])
        self.assertNotEqual(stored["created_at"], "2026-01-01T00:00:00Z")

    def test_guest_flags_fail_closed(self):
        os.environ["TEST_GUEST_FLAG"] = "flase"
        self.assertFalse(main.enabled_env("TEST_GUEST_FLAG"))
        os.environ["TEST_GUEST_FLAG"] = ""
        self.assertFalse(main.enabled_env("TEST_GUEST_FLAG"))
        os.environ["TEST_GUEST_FLAG"] = "true"
        self.assertTrue(main.enabled_env("TEST_GUEST_FLAG"))
        del os.environ["TEST_GUEST_FLAG"]

    def test_cover_urls_block_non_public_networks(self):
        blocked = [
            "http://example.com/cover.jpg",
            "https://127.0.0.1/cover.jpg",
            "https://10.0.0.1/cover.jpg",
            "https://169.254.169.254/latest/meta-data",
            "https://[::1]/cover.jpg",
            "https://user:password@example.com/cover.jpg",
            "https://example.com:8443/cover.jpg",
        ]
        for url in blocked:
            self.assertIsNone(main._public_cover_target(url), url)

        self.assertIsNotNone(
            main._public_cover_target("https://8.8.8.8/cover.jpg")
        )

    def test_cover_hostname_rejects_private_or_mixed_dns_answers(self):
        def private_resolver(*args, **kwargs):
            return [
                (main.socket.AF_INET, main.socket.SOCK_STREAM, 6, "", ("10.0.0.1", 443))
            ]

        def mixed_resolver(*args, **kwargs):
            return [
                (main.socket.AF_INET, main.socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
                (main.socket.AF_INET, main.socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
            ]

        def public_resolver(*args, **kwargs):
            return [
                (main.socket.AF_INET6, main.socket.SOCK_STREAM, 6, "", ("2606:4700:4700::1111", 443, 0, 0)),
                (main.socket.AF_INET, main.socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443)),
            ]

        url = "https://covers.example/cover with space.jpg#preview"
        self.assertIsNone(main._public_cover_target(url, private_resolver))
        self.assertIsNone(main._public_cover_target(url, mixed_resolver))
        target = main._public_cover_target(url, public_resolver)
        self.assertIsNotNone(target)
        self.assertEqual(
            target[2],
            ["2606:4700:4700::1111", "1.1.1.1"],
        )

    def test_lookup_returns_one_available_copy(self):
        main.conn.executemany(
            "INSERT INTO books (title, author, isbn, checked_out_at) VALUES (?, ?, ?, ?)",
            [
                ("Test Book", "Test Author", "0-306-40615-2", None),
                (
                    "Test Book",
                    "Test Author",
                    "9780306406157",
                    "2026-09-01T00:00:00Z",
                ),
            ],
        )
        main.conn.commit()

        result = main.guest_checkout_lookup(
            "9780306406157",
            current_user={"username": "guest", "role": main.ROLE_GUEST},
        )

        self.assertEqual(result.title, "Test Book")
        self.assertEqual(result.available_count, 1)
        self.assertEqual(result.total_count, 2)
        self.assertIsNotNone(result.book_id)

    def test_guest_shelf_visibility_is_a_separate_opt_in(self):
        original = main.GUEST_SHELF_ACCESS_ENABLED
        try:
            book = main.Book(
                id=1,
                title="Shelf Test",
                shelf_id=1,
                shelf_column=2,
                shelf_row=3,
            )
            guest = {"username": "guest", "role": main.ROLE_GUEST}

            main.GUEST_SHELF_ACCESS_ENABLED = False
            hidden = main.book_for_user(book, guest)
            self.assertIsNone(hidden.shelf_id)
            with self.assertRaises(main.HTTPException):
                main.require_shelf_reader(guest)

            main.GUEST_SHELF_ACCESS_ENABLED = True
            visible = main.book_for_user(book, guest)
            self.assertEqual(
                (visible.shelf_id, visible.shelf_column, visible.shelf_row),
                (1, 2, 3),
            )
            self.assertEqual(main.require_shelf_reader(guest), guest)
        finally:
            main.GUEST_SHELF_ACCESS_ENABLED = original


class LoginThrottleTests(unittest.TestCase):
    def test_locks_after_the_limit_and_unlocks_as_failures_age_out(self):
        throttle = main.LoginThrottle(max_failures=3, window_seconds=600)
        for t in (0, 10, 20):
            self.assertEqual(throttle.retry_after("ann", now=t), 0)
            throttle.record_failure("ann", now=t)
        # Locked until the first failure is ten minutes old.
        self.assertEqual(throttle.retry_after("ann", now=30), 570)
        self.assertEqual(throttle.retry_after("ANN ", now=30), 570, "usernames are not case-sensitive here")
        self.assertEqual(throttle.retry_after("bob", now=30), 0, "other accounts are unaffected")
        self.assertEqual(throttle.retry_after("ann", now=600), 0)

    def test_success_clears_the_count(self):
        throttle = main.LoginThrottle(max_failures=2, window_seconds=600)
        throttle.record_failure("ann", now=0)
        throttle.reset("ann")
        throttle.record_failure("ann", now=1)
        self.assertEqual(throttle.retry_after("ann", now=2), 0)

    def test_tracking_table_is_bounded(self):
        throttle = main.LoginThrottle(max_failures=5, window_seconds=600)
        throttle.MAX_TRACKED = 50
        for i in range(500):
            throttle.record_failure(f"made-up-{i}", now=i)
        self.assertLessEqual(len(throttle._failures), 50)


class LoginEndpointTests(unittest.TestCase):
    PASSWORD = "correct horse battery"

    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.client = TestClient(main.app)

    def setUp(self):
        main.conn.execute("DELETE FROM users")
        main.conn.execute("INSERT INTO users (username, hashed_password) VALUES (?, ?)",
                          ("ann", main.pwd_context.hash(self.PASSWORD)))
        main.conn.commit()
        self.original_throttle = main.login_throttle
        main.login_throttle = main.LoginThrottle(max_failures=3, window_seconds=900)

    def tearDown(self):
        main.login_throttle = self.original_throttle
        main.conn.execute("DELETE FROM users")
        main.conn.commit()

    def login(self, password, username="ann"):
        return self.client.post("/token", data={"username": username, "password": password})

    def test_repeated_failures_are_refused_without_checking_the_password(self):
        for _ in range(3):
            self.assertEqual(self.login("wrong").status_code, 400)
        locked = self.login(self.PASSWORD)
        self.assertEqual(locked.status_code, 429, "even the right password waits out the lock")
        self.assertIn("Too many failed sign-in attempts", locked.json()["detail"])
        self.assertGreater(int(locked.headers["Retry-After"]), 0)

    def test_success_resets_the_count(self):
        self.assertEqual(self.login("wrong").status_code, 400)
        self.assertEqual(self.login("wrong").status_code, 400)
        self.assertEqual(self.login(self.PASSWORD).status_code, 200)
        for _ in range(2):
            self.assertEqual(self.login("wrong").status_code, 400)
        self.assertEqual(self.login(self.PASSWORD).status_code, 200)

    def test_unknown_username_looks_like_a_wrong_password(self):
        with mock.patch.object(main.pwd_context, "verify", wraps=main.pwd_context.verify) as verify:
            response = self.login("anything", username="nobody")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"], "Incorrect username or password")
        verify.assert_called_once()

    def test_old_weak_hash_is_upgraded_on_sign_in(self):
        from passlib.hash import pbkdf2_sha256
        weak = pbkdf2_sha256.using(rounds=29000).hash(self.PASSWORD)
        main.conn.execute("UPDATE users SET hashed_password=? WHERE username='ann'", (weak,))
        main.conn.commit()

        self.assertEqual(self.login(self.PASSWORD).status_code, 200)
        stored = main.conn.execute("SELECT hashed_password FROM users WHERE username='ann'").fetchone()[0]
        self.assertIn(f"${main.PASSWORD_HASH_ROUNDS}$", stored)
        self.assertEqual(self.login(self.PASSWORD).status_code, 200, "the upgraded hash still verifies")


class SeriesLookupTests(unittest.TestCase):
    """Offline: catalogue calls are replaced, so these test the choosing and
    parsing, not the catalogues."""

    def test_split_series_does_not_glue_namings_together(self):
        name, index = main.split_series(
            "The Kingkiller Chronicle, Day 1; Daw Books Collectors #1396")
        self.assertNotEqual(index, 1396)
        self.assertNotIn("Daw", name)
        self.assertEqual(main.split_series("The Wheel of Time ; 1"), ("The Wheel of Time", 1))
        self.assertEqual(main.split_series("Dune (1); Dune Chronicles"), ("Dune", 1))

    def test_reading_order_is_not_part_of_the_series_name(self):
        self.assertEqual(main.clean_series("The Chronicles of Narnia (Publication Order)"),
                         "The Chronicles of Narnia")
        self.assertEqual(main.clean_series("The Chronicles of Narnia (Chronological Order)"),
                         "The Chronicles of Narnia")
        self.assertEqual(main.clean_series("The Order of the Phoenix"), "The Order of the Phoenix")

    def test_first_series_wins_and_takes_number_from_an_agreeing_source(self):
        picked = main._pick_series([
            ("hardcover", None, None),
            ("openlibrary_work", "The Wheel of Time", None),
            ("wikidata", "Cosmere", 4),
            ("openlibrary_edition", "Wheel of Time series", 1),
        ])
        self.assertEqual(picked, ("The Wheel of Time", 1))

    def test_pick_series_stops_before_later_sources_are_fetched(self):
        def sources():
            yield ("hardcover", "Dune", 2)
            raise AssertionError("later sources must not be asked")
        self.assertEqual(main._pick_series(sources()), ("Dune", 2))

    def test_hardcover_isbn_match_prefers_series_and_trusts_standalones(self):
        responses = [{"editions": [{"book": {"title": "Catching Fire", "book_series": [
            {"position": 2, "series": {"name": "The Hunger Games"}}]}}]}]
        with mock.patch.object(main, "_hardcover_query", side_effect=lambda *a, **k: responses.pop(0)):
            self.assertEqual(main._hardcover_series("9780439023498", "Catching Fire", "Suzanne Collins"),
                             ("The Hunger Games", 2))

        calls = []
        def standalone(query, variables, notes=None):
            calls.append(query)
            return {"editions": [{"book": {"title": "Project Hail Mary", "book_series": []}}]}
        with mock.patch.object(main, "_hardcover_query", side_effect=standalone):
            self.assertEqual(main._hardcover_series("9780593135204", "Project Hail Mary", "Andy Weir"),
                             (None, None))
        self.assertEqual(len(calls), 1, "a book found by ISBN must not fall through to a title search")

    def test_hardcover_title_search_checks_the_author(self):
        results = {"search": {"results": {"hits": [
            {"document": {"title": "Dune", "author_names": ["Someone Else"],
                          "featured_series": {"position": 9, "series": {"name": "Wrong"}}}},
            {"document": {"title": "Dune", "author_names": ["Frank Herbert"],
                          "featured_series": {"position": 1, "series": {"name": "Dune"}}}},
        ]}}}
        with mock.patch.object(main, "_hardcover_query", return_value=results):
            self.assertEqual(main._hardcover_series(None, "Dune", "Frank Herbert"), ("Dune", 1))

    def test_placeholder_isbn_is_never_sent_to_hardcover(self):
        seen = []
        def record(query, variables, notes=None):
            seen.append(variables)
            return None
        with mock.patch.object(main, "_hardcover_query", side_effect=record):
            main._hardcover_series("0000000000", "Some Book", None)
        self.assertNotIn("isbns", seen[0])


if __name__ == "__main__":
    unittest.main()
