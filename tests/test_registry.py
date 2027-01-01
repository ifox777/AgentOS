import tempfile
import unittest
from pathlib import Path
from agentos.registry import Registry, Refused, StatePaths

class Catalog:
    def contains(self, project): return project == 'demo'

class Sessions:
    def __init__(self): self.pairs = {(r, 's-' + r) for r in ('lead', 'member', 'reviewer')}
    def valid(self, project, role, session): return project == 'demo' and (role, session) in self.pairs

class Scopes:
    def __init__(self): self.allowed = {(r, 'draft') for r in ('lead', 'member', 'reviewer')}
    def permits(self, project, role, scope): return project == 'demo' and (role, scope) in self.allowed

class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = StatePaths(Path(self.tmp.name) / 'registry.sqlite')
        self.sessions, self.scopes = Sessions(), Scopes()
        self.registry = self.open()
        for role in ('lead', 'member', 'reviewer'):
            self.registry.bind_role('demo', role, 's-' + role)
    def tearDown(self):
        self.registry.close()
        self.tmp.cleanup()
    def open(self): return Registry(Catalog(), self.sessions, self.scopes, self.paths, clock=lambda: 100)
    def create(self, request='req', role='member', scope='draft'):
        return self.registry.create('demo', request, 'Prepare a draft', role, scope)
    def test_direct_routes_and_durable_binding(self):
        member, _ = self.create()
        lead, _ = self.create('lead-request', 'lead')
        self.assertEqual((member['session'], lead['session']), ('s-member', 's-lead'))
        self.registry.close()
        self.registry = self.open()
        self.assertEqual(self.registry.get(member['id'])['role'], 'member')
        self.assertEqual(self.create('after-reopen')[0]['session'], 's-member')
        with self.assertRaises(Refused): self.registry.bind_role('demo', 'member', 's-lead')
    def test_scope_and_identity_fail_closed(self):
        with self.assertRaises(Refused): self.create(scope='outside')
        self.sessions.pairs.remove(('member', 's-member'))
        with self.assertRaises(Refused): self.create()
        with self.assertRaises(Refused): self.registry.create('missing', 'x', 'g', 'member', 'draft')
    def test_request_dedup_and_contract_conflict(self):
        original, duplicate = self.create()
        self.assertFalse(duplicate)
        replay, duplicate = self.create()
        self.assertTrue(duplicate)
        self.assertEqual(original['id'], replay['id'])
        with self.assertRaises(Refused): self.registry.create('demo', 'req', 'A different goal', 'member', 'draft')
        self.assertNotEqual(self.create('another')[0]['id'], original['id'])
    def test_approval_scope_expiry_and_independence(self):
        order, _ = self.create()
        oid = order['id']
        with self.assertRaises(Refused): self.registry.start(oid)
        with self.assertRaises(Refused): self.registry.approve(oid, 'member', 'draft', 200)
        with self.assertRaises(Refused): self.registry.approve(oid, 'reviewer', 'other', 200)
        with self.assertRaises(Refused): self.registry.approve(oid, 'reviewer', 'draft', 100)
        self.assertTrue(self.registry.approve(oid, 'reviewer', 'draft', 200))
        self.assertFalse(self.registry.approve(oid, 'reviewer', 'draft', 200))
        self.sessions.pairs.remove(('reviewer', 's-reviewer'))
        with self.assertRaises(Refused): self.registry.start(oid)
        self.sessions.pairs.add(('reviewer', 's-reviewer'))
        self.assertEqual(self.registry.start(oid)['status'], 'running')
        with self.assertRaises(Refused): self.registry.start(oid)
    def test_recovery_is_fenced_and_requires_new_approval(self):
        order, _ = self.create()
        self.registry.approve(order['id'], 'reviewer', 'draft', 200)
        running = self.registry.start(order['id'])
        with self.assertRaises(Refused): self.registry.stop(order['id'], 'wrong')
        self.registry.stop(order['id'], running['attempt'])
        with self.assertRaises(Refused): self.registry.recover(order['id'], running['attempt'], running['generation'], confirmed_unstarted=False)
        with self.assertRaises(Refused): self.registry.recover(order['id'], running['attempt'], running['generation'] + 1, confirmed_unstarted=True)
        recovered = self.registry.recover(order['id'], running['attempt'], running['generation'], confirmed_unstarted=True)
        self.assertEqual(recovered['status'], 'queued')
        with self.assertRaises(Refused): self.registry.start(order['id'])
        self.registry.approve(order['id'], 'reviewer', 'draft', 200)
        restarted = self.registry.start(order['id'])
        self.assertNotEqual(restarted['attempt'], running['attempt'])
        with self.assertRaises(Refused): self.registry.stop(order['id'], running['attempt'])

if __name__ == '__main__': unittest.main()
