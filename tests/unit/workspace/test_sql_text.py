"""A string that opens like a SQL statement is one only when the grammar goes on."""

from __future__ import annotations

import time

import pytest

from repowise.core.workspace.sql_text import reads_as_sql

_SQL = """\
UPDATE users SET a = 1
update users u set name = ? where id = ?
UPDATE a JOIN b ON a.x = b.x SET a.y = 1
UPDATE repowise_hole SET x = 1
UPDATE users repowise_hole WHERE id = 1
SELECT x FROM orders {where}
SELECT * FROM {$wpdb->prefix}posts p WHERE p.ID = %d
select 'active' status from users where id = 1
select id uid from users where id = 1
delete u from users u where u.id = 1
UPDATE "user" SET "x" = $1
delete from users
Delete from users where id = 3
DELETE FROM users u USING b WHERE u.id = b.id
DELETE FROM %[1]s WHERE expires_at IS NOT NULL
select id from users
Select * from users
select name, id from users u where u.x is null
select u.name from users u
SELECT COUNT(m) FROM FetchJob m
select m from Job m
SELECT * FROM {row['name']} LIMIT 1
select created at time zone 'utc' from users
SELECT now()
select distinct name from users order by name
SELECT c.id, alias FROM carts c LEFT JOIN users u ON u.id = c.owner_id
SELECT a FROM t1, t2 WHERE t1.a = t2.a
SELECT id FROM (SELECT 1) x
SELECT id FROM users FOR UPDATE
select id from users where active
SELECT id FROM users WHERE active ORDER BY id
DELETE FROM users WHERE banned AND NOT kept
SELECT id FROM users WHERE is_valid(token)
SELECT NAME FROM CUSTOMERS C
UPDATE carts USE INDEX (i) SET n = 1
UPDATE carts PARTITION (p0) SET n = 1
SELECT id FROM users AS OF SYSTEM TIME '-1s' WHERE id = 1
select name username from users order by name
select id uid from users where email like ?
select amount total from payments where deleted_at is null
select balance current from accounts for update
select balance current from accounts a join users u on a.id = u.account
select id uid from users where id in (?)
SELECT id FROM dbo..Orders WHERE id = 1
UPDATE carts c JOIN users u ON u.id = c.user_id SET c.n = 1
UPDATE carts WITH (ROWLOCK) SET n = 1
UPDATE carts, users u SET carts.n = u.n
update carts set (a, b) = (1, 2)
SELECT /* c */ id FROM users -- tail
(SELECT a FROM b) UNION (SELECT c FROM d)
insert into users (a, b) values (1, 2)
INSERT INTO accounts SELECT 1
INSERT INTO public.""Roles""(""Id"", ""Name"") SELECT 1
SELECT \\"Id\\" FROM \\"Profiles\\"
INSERT INTO \\"Config\\" (\\"Key\\") VALUES (?)
insert into %s values (?)""".splitlines()

_CUT = [
    "SELECT o.id FROM orders o, ",
    "SELECT id FROM users, ",
    "SELECT C.ID FROM CUSTOMER CUST",
    "SELECT ID FROM INVOICE INV ",
    "select * from users u ",
    "select u.id from users u ",
    "SELECT id FROM users u",
    "DELETE FROM users u ",
    "UPDATE users SET ",
    "INSERT INTO users ",
    "SELECT id FROM users WHERE ",
]

_PROSE = """\
Update an existing API
Update API
Update the set of rules
UPDATE THE LIST
Update an annotation (color, style, note).
Update summary - repowise_hole
update user repowise_hole
Delete from the list
delete from the list
DELETE FROM THE LIST
Delete from cart
Delete an API by ID
UPDATE failed
Update failed: could not set x=1
Update settings, set values = defaults
Update user {id} and set role=admin
update cache: set failed, ttl=%d
Select a file (*.csv) from disk
Select items (max 5) from list
delete from users: %w
insert into users: %v
delete rows from table where id = %s
Insert into slot (optional) failed
Select an item from the menu
select an item from the menu
Select an item from the menu (or type one)
Select the id from users
Select file from disk
select the operating system / protocol to use from the device
Select files from disk, then upload them
Insert into
Insert into the table
Insert into the database (optional)
select a plan from pricing where available
Select the first item from cart; then pay
select a plan from the menu where you want it?
select a user from the list where {name} appears
select a value from the dropdown where it exists
select a room from the lobby where friends are like you
select a channel from the sidebar, then join
select a date from the calendar for update reminders""".splitlines()


@pytest.mark.parametrize("text", [*_SQL, *_CUT])
def test_a_statement_or_the_start_of_one_reads_as_sql(text: str) -> None:
    assert reads_as_sql(text)


@pytest.mark.parametrize("text", _PROSE)
def test_a_sentence_that_opens_with_a_sql_verb_does_not(text: str) -> None:
    assert not reads_as_sql(text)


@pytest.mark.parametrize(
    "piece", ["x y, ", '"', "(", "from ", "where ", "a b ", "%[1]", " ", "/* ", "{$a}", "a:"]
)
def test_a_long_text_is_judged_in_linear_time(piece: str) -> None:
    began = time.perf_counter()
    for opener in ("select ", "select top", "DELETE FROM ", "UPDATE ", "INSERT INTO "):
        reads_as_sql(opener + piece * 10_000)
    assert time.perf_counter() - began < 5
