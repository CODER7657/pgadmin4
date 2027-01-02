##########################################################################
#
# pgAdmin 4 - PostgreSQL Tools
#
# Copyright (C) 2013 - 2026, The pgAdmin Development Team
# This software is released under the PostgreSQL Licence
#
##########################################################################

"""Explain puts EXPLAIN in front of the selected text, which only applies to
the first statement, so the server ran any others. Explain must refuse a
selection with more than one statement, and work as before on a single one."""

import json
import secrets

from pgadmin.browser.server_groups.servers.databases.tests import utils as \
    database_utils
from pgadmin.utils.route import BaseTestGenerator
from regression import parent_node_dict
from regression.python_test_utils import test_utils as utils
from pgadmin.tools.sqleditor.tests.execute_query_test_utils \
    import async_poll

REFUSED = 'Only one statement can be explained at a time'
TABLE = 'explain_single_statement'
DELETE = 'DELETE FROM ' + TABLE


class TestExplainSingleStatement(BaseTestGenerator):
    """Explain shows the plan of one statement and never runs another."""

    # error is None if a plan is expected, rows is what the table of two rows
    # has left.
    scenarios = [(name, {**dict(options={}, before=None, error=None, rows=2,
                                max_version=None, min_version=None,
                                auto_commit=True, server_cursor=False),
                         **values}) for name, values in [
        # More than one statement
        ('A statement that changes data after the first',
         dict(sql='SELECT 1; ' + DELETE, error=REFUSED)),
        ('Explain Analyze',
         dict(sql=DELETE + '; SELECT 1', options={'analyze': True},
              error=REFUSED)),
        ('A COMMIT in between',
         dict(sql='SELECT 1; COMMIT; ' + DELETE, error=REFUSED)),
        ('Auto commit turned off',
         dict(sql='SELECT 1; ' + DELETE, auto_commit=False, error=REFUSED)),
        ('A server cursor',
         dict(sql='SELECT 1; ' + DELETE, server_cursor=True, error=REFUSED)),
        ('A comment that holds a quote',
         dict(sql="SELECT 1 /* ' */; " + DELETE + " --'", error=REFUSED)),
        ('A backslash before a quote in a standard string',
         dict(sql=r"SELECT 'a\'; " + DELETE + " --'", error=REFUSED)),
        ('A transaction block',
         dict(sql='BEGIN; ' + DELETE + '; COMMIT',
              error='syntax error at or near "BEGIN"')),
        # One statement
        ('A semicolon at the end', dict(sql=DELETE + ';')),
        ('Comments that hold semicolons',
         dict(sql='-- a; b\nSELECT 1 /* c; /* d; */ e; */; -- f; g')),
        ('Strings that hold semicolons',
         dict(sql="SELECT ';', E'\\';', $$;$$, $a$;$$;$a$, '%s', 5 % 2")),
        ('A backslash before a quote with standard_conforming_strings off',
         dict(before='SET standard_conforming_strings = off',
              sql=r"SELECT 'a\'; " + DELETE + " --'", max_version=189999)),
        ('Explain Analyze runs the statement',
         dict(sql=DELETE, options={'analyze': True}, rows=0)),
        ('A generic plan with a parameter',
         dict(sql='SELECT * FROM ' + TABLE + ' WHERE id = $1',
              options={'generic_plan': True}, min_version=160000)),
        # Errors in one statement
        ('A table that does not exist',
         dict(sql='SELECT * FROM no_such_table',
              error='relation "no_such_table" does not exist')),
        ('A parameter', dict(sql='SELECT $1',
                             error='there is no parameter $1')),
        ('EXPLAIN that is already there',
         dict(sql='EXPLAIN SELECT 1',
              error='syntax error at or near "EXPLAIN"')),
    ]]

    def setUp(self):
        version = self.server_information['server_version']
        if (self.max_version and version > self.max_version) or \
                (self.min_version and version < self.min_version):
            self.skipTest('Not supported by this server version.')

        database_info = parent_node_dict["database"][-1]
        self.server_id = database_info["server_id"]
        self.db_id = database_info["db_id"]
        self.db_name = database_info["db_name"]
        db_con = database_utils.connect_database(
            self, utils.SERVER_GROUP, self.server_id, self.db_id)
        if db_con["info"] != "Database connected.":
            raise Exception("Could not connect to the database.")

        self.run_on_server(
            'DROP TABLE IF EXISTS {0}; CREATE TABLE {0} AS '
            'SELECT generate_series(1, 2) AS id'.format(TABLE))

        self.trans_id = str(secrets.choice(range(1, 9999999)))
        response = self.tester.post(
            '/sqleditor/initialize/sqleditor/{0}/{1}/{2}/{3}'.format(
                self.trans_id, utils.SERVER_GROUP, self.server_id,
                self.db_id),
            data=json.dumps({"dbname": self.db_name}))
        self.assertEqual(response.status_code, 200)

    def run_on_server(self, sql):
        connection = utils.get_db_connection(
            self.db_name, self.server['username'],
            self.server['db_password'], self.server['host'],
            self.server['port'], self.server['sslmode'])
        try:
            connection.autocommit = True
            cursor = connection.cursor()
            cursor.execute(sql)
            return cursor.fetchall() if cursor.description else None
        finally:
            connection.close()

    def execute(self, sql, explain_plan=None):
        response = self.tester.post(
            '/sqleditor/query_tool/start/' + self.trans_id,
            data=json.dumps({"sql": sql, "explain_plan": explain_plan}),
            content_type='html/json')
        self.assertEqual(response.status_code, 200)
        response = async_poll(tester=self.tester,
                              poll_url='/sqleditor/poll/' + self.trans_id)
        self.assertEqual(response.status_code, 200)
        return json.loads(response.data.decode('utf-8'))

    def set_option(self, name, value):
        response = self.tester.post(
            '/sqleditor/{0}/{1}'.format(name, self.trans_id),
            data=json.dumps(value), content_type='html/json')
        self.assertEqual(response.status_code, 200)

    def runTest(self):
        self.set_option('auto_commit', self.auto_commit)
        self.set_option('server_cursor', self.server_cursor)
        if self.before:
            self.execute(self.before)

        response = self.execute(
            self.sql, {"format": "json", "analyze": False, **self.options})
        if not self.auto_commit:
            self.execute('COMMIT;')

        rows = self.run_on_server('SELECT count(*) FROM ' + TABLE)[0][0]
        self.assertEqual(int(rows), self.rows)

        if self.error is None:
            self.assertEqual(response['success'], 1, response['errormsg'])
            self.assertIn('Plan',
                          json.loads(response['data']['result'][0][0])[0])
        else:
            self.assertEqual(response['success'], 0)
            self.assertIn(self.error, response['errormsg'])
            # The editor needs this to mark the position of the error.
            self.assertGreater(response['data']['explain_query_length'],
                               len(self.sql))

    def tearDown(self):
        self.tester.delete('/sqleditor/close/' + self.trans_id)
        self.run_on_server('DROP TABLE ' + TABLE)
        database_utils.disconnect_database(self, self.server_id, self.db_id)
