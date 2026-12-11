#!/usr/bin/env python3
"""Tests for tools/build.py, aimed at what it REFUSES.

The happy path proves itself: if the build is green, every plugin in the repo compiled. What
needs testing is the other half - a manifest that lies, a commit that is a branch name, a jar
built for the wrong Java. Those are the checks that stop a bad plugin reaching a player, and a
check nobody tests is a check with a hole in it.

Each case below builds a real manifest in a copy of the repo and runs the real builder over it,
so what is being tested is the script as it ships. The client jar is downloaded once and reused.

    python3 tools/test_build.py [filter]
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# A manifest that works, which every case below breaks in exactly one way.
GOOD = {
    'name': 'Coordinates',
    'description': 'Shows your world position in the corner of the viewport',
    'author': 'Corey',
    'version': '1.0',
    'repository': 'https://github.com/coreysho/DeathPlateau-Client.git',
    'commit': '48cd52f7e59f7bf4effa10455e4568e413d3474b',
    'sourceDir': 'plugins/src',
    'pluginClass': 'deathplateau.plugins.CoordinatesPlugin',
}

# (name, changes to GOOD, what the failure must mention). A change of None drops the key.
CASES = [
    ('a manifest with no version', {'version': None}, 'no version'),
    ('a manifest with no pluginClass', {'pluginClass': None}, 'no pluginClass'),
    ('a commit that is a branch name', {'commit': 'main'}, 'full 40-character sha'),
    ('a commit abbreviated to 7 characters', {'commit': '48cd52f'}, 'full 40-character sha'),
    ('a commit that does not exist',
     {'commit': '0123456789abcdef0123456789abcdef01234567'}, 'git fetch'),
    ('a repository served over plain http',
     {'repository': 'http://github.com/coreysho/DeathPlateau-Client.git'}, 'https'),
    ('a url of the submitter\'s own served over plain http',
     {'url': 'http://example.com/mytool.jar'}, 'url must be https'),
    ('a sourceDir that is not in that commit', {'sourceDir': 'nope/src'}, 'not a directory'),
    ('a sourceDir that climbs out of the checkout',
     {'sourceDir': '../../../etc'}, 'climbs out'),
    ('a pluginClass that the source does not build',
     {'pluginClass': 'deathplateau.plugins.NoSuchPlugin'}, 'is not in what that source built'),
    ('a clientApi that is not a number', {'clientApi': 'two'}, 'whole number'),
    # The check that makes the manifest worth anything: it may not promise less than the code
    # needs. The source here declares nothing, so anything positive is allowed - what is not
    # allowed is the other way round, which the apiLevel case below covers.
    ('a clientApi past what the client provides', {'clientApi': '9999'}, 'provides'),
]


def run(*cmd, **kwargs):
    return subprocess.run(list(cmd), capture_output=True, text=True, **kwargs)


def write_manifest(path, values):
    with open(path, 'w', encoding='utf-8') as f:
        for key, value in values.items():
            if value is not None:
                f.write('%s=%s\n' % (key, value))


class Repo(object):
    """A copy of this repo with only the plugins the test puts in it."""

    def __init__(self, work, client_jar=None):
        self.dir = os.path.join(work, 'repo')
        os.makedirs(os.path.join(self.dir, 'plugins'))
        shutil.copytree(HERE, os.path.join(self.dir, 'tools'))
        shutil.copy(os.path.join(ROOT, 'client.version'), self.dir)
        # The client jar is 700KB and the same every time: downloaded once by the first build and
        # handed to the rest, so twelve cases do not mean twelve downloads.
        if client_jar:
            os.makedirs(os.path.join(self.dir, 'out'))
            shutil.copy(client_jar, os.path.join(self.dir, 'out', 'client.jar'))

    def build(self, *args):
        return run(sys.executable, os.path.join(self.dir, 'tools', 'build.py'), *args,
                   cwd=self.dir)


# A stand-in for "java -jar plugin-dexer.jar ... in.jar out.jar": what it does is chosen by the
# FAKE_DEXER environment variable, so each verdict of the real converter can be produced at will.
FAKE_JAVA = r"""#!/bin/sh
for last; do :; done
case "$FAKE_DEXER" in
  ok) printf 'dex %s' "$FAKE_BYTES" > "$last"; echo "converted"; exit 0 ;;
  phones) echo "not for phones: it uses java.awt.Robot"; echo "  more detail"; exit 3 ;;
  fail) echo "D8 crashed"; exit 1 ;;
  silent) exit 0 ;;
esac
exit 9
"""


def phone_tests(work, build):
    fails = [0]

    def check(ok, what):
        print(('  ok   ' if ok else 'FAIL   ') + what)
        if not ok:
            fails[0] += 1

    bin_dir = os.path.join(work, 'fakejava')
    os.makedirs(bin_dir)
    with open(os.path.join(bin_dir, 'java'), 'w') as f:
        f.write(FAKE_JAVA)
    os.chmod(os.path.join(bin_dir, 'java'), 0o755)
    jars = os.path.join(work, 'phonejars')
    os.makedirs(jars)
    desktop = os.path.join(jars, 'mytool.jar')
    with open(desktop, 'wb') as f:
        f.write(b'desktop')
    phone = ('dexer.jar', 'android.jar', 'd8.jar')

    def convert(mode, data='x'):
        os.environ['FAKE_DEXER'] = mode
        os.environ['FAKE_BYTES'] = data
        try:
            return build.convert_for_phones(bin_dir, phone, desktop, 'mytool', jars), None
        except build.Fail as e:
            return None, str(e)
        finally:
            del os.environ['FAKE_DEXER'], os.environ['FAKE_BYTES']

    (path, why), err = convert('ok', 'one')
    check(path is not None and why is None and err is None, 'a converted plugin has a phone build')
    if path:
        name = os.path.basename(path)
        check(name == 'mytool-android-%s.jar' % build.sha256(path)[:12],
              'the phone build is named by its own checksum (%s)' % name)
        check(not os.path.exists(os.path.join(jars, 'mytool-android.jar')),
              'no unnamed phone build is left behind')
    (other, _), _ = convert('ok', 'two')
    check(path and other and os.path.basename(other) != os.path.basename(path),
          'a different phone build gets a different name, never the old one\'s')

    result, err = convert('phones')
    check(result == (None, 'it uses java.awt.Robot'),
          'a plugin that is not for phones is skipped, with the reason (%r)' % (result,))
    result, err = convert('fail')
    check(result is None and err and 'D8 crashed' in err,
          'a converter that fails fails the build, with what it said')
    result, err = convert('silent')
    check(result is None and err is not None, 'a converter that says ok but writes nothing fails the build')
    result, err = convert('unknown')
    check(result is None and err is not None, 'any other exit code fails the build')

    # Where the SDK pieces are looked for.
    sdk = os.path.join(work, 'sdk')
    saved = dict((k, os.environ.pop(k)) for k in ('ANDROID_HOME', 'ANDROID_SDK_ROOT') if k in os.environ)
    try:
        found, why = build.find_phone_sdk()
        check(found is None and 'ANDROID_HOME' in why, 'no SDK: no phone builds, and it says why')
        os.environ['ANDROID_HOME'] = sdk
        os.makedirs(os.path.join(sdk, 'platforms', build.PHONE_PLATFORM))
        open(os.path.join(sdk, 'platforms', build.PHONE_PLATFORM, 'android.jar'), 'w').close()
        found, why = build.find_phone_sdk()
        check(found is None and build.PHONE_BUILD_TOOLS in why,
              'an SDK without the pinned build tools is not used, and it says which')
        os.makedirs(os.path.join(sdk, 'build-tools', build.PHONE_BUILD_TOOLS, 'lib'))
        open(os.path.join(sdk, 'build-tools', build.PHONE_BUILD_TOOLS, 'lib', 'd8.jar'), 'w').close()
        found, why = build.find_phone_sdk()
        check(found is not None and found[0].endswith('android.jar') and found[1].endswith('d8.jar'),
              'an SDK with both is used')
    finally:
        os.environ.pop('ANDROID_HOME', None)
        os.environ.update(saved)

    # Keeping an earlier phone build when none is made.
    earlier = {'version': '1.0', 'sha256': 'aa', 'androidUrl': 'https://x/a.jar', 'androidSha256': 'bb'}
    for changes, kept, what in (({}, True, 'the same jar keeps its earlier phone build'),
                                ({'version': '1.1'}, False, 'a new version does not keep it'),
                                ({'sha256': 'cc'}, False, 'a repackaged jar does not keep it')):
        entry = {'version': '1.0', 'sha256': 'aa'}
        entry.update(changes)
        got = build.keep_phone_build(earlier, entry)
        check(got == kept and (entry.get('androidSha256') == 'bb') == kept, what)
    entry = {'version': '1.0', 'sha256': 'aa'}
    check(not build.keep_phone_build({'version': '1.0', 'sha256': 'aa'}, entry)
          and 'androidUrl' not in entry, 'an entry that had none gets none')
    check(not build.keep_phone_build(None, entry), 'a new plugin gets none')

    # The real converter, when there is one to run.
    dexer = os.environ.get('DP_PLUGIN_DEXER')
    if not dexer or build.find_phone_sdk()[0] is None:
        print('  --   the real converter is not run here (needs DP_PLUGIN_DEXER and an Android SDK)')
        return fails[0]
    r = run(sys.executable, os.path.join(HERE, 'build.py'), cwd=ROOT)
    check(r.returncode == 0, 'the repo builds with phone builds')
    with open(os.path.join(ROOT, 'out', 'index.json'), encoding='utf-8') as f:
        entries = json.load(f)['plugins']
    rows = {}
    with open(os.path.join(ROOT, 'out', 'built.tsv'), encoding='utf-8') as f:
        for line in f:
            cols = line.rstrip('\n').split('\t')
            rows[cols[0]] = cols
    for entry in entries:
        row = rows.get(entry['id'], [])
        check(len(row) == 4 and row[3] != '-' and entry.get('androidUrl', '').endswith('/' + os.path.basename(row[3]))
              and entry['androidUrl'].startswith('https://github.com/coreysho/DeathPlateau-Plugins/releases/download/%s-%s/'
                                                 % (entry['id'], entry['version'])),
              '%s: the index points at the phone build built.tsv publishes' % entry['id'])
        if len(row) == 4 and row[3] != '-':
            path = os.path.join(ROOT, row[3])
            check(build.sha256(path) == entry.get('androidSha256'), '%s: its checksum is the file\'s' % entry['id'])
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
            check('classes.dex' in names and not any(n.endswith('.class') for n in names),
                  '%s: it holds dex and no class files' % entry['id'])
    return fails[0]


def main():
    only = sys.argv[1] if len(sys.argv) > 1 else None
    fails = 0

    work = tempfile.mkdtemp(prefix='testbuild')
    try:
        # 1. The real repo builds. This also warms the client jar for everything below.
        print('1. the repo as it stands')
        r = run(sys.executable, os.path.join(HERE, 'build.py'), cwd=ROOT)
        ok = r.returncode == 0
        print(('  ok   ' if ok else 'FAIL   ') + 'every plugin in plugins/ builds and checks out')
        if not ok:
            print((r.stdout + r.stderr)[-2000:])
            fails += 1
            return 1
        built = [l for l in r.stdout.split('\n') if l.strip().startswith('ok')]
        print(('  ok   ' if len(built) >= 2 else 'FAIL   ')
              + '...all %d of them (%d)' % (len(built), len(built)))
        if len(built) < 2:
            fails += 1

        index = os.path.join(ROOT, 'out', 'index.json')
        ok = os.path.isfile(index)
        print(('  ok   ' if ok else 'FAIL   ') + 'an index is written')
        if not ok:
            fails += 1

        # Every class in every jar must be Java 8, which is what the client runs. This is the
        # bug the first version of this builder shipped: a JDK 21 writes class version 65 and
        # the jar installs perfectly and never loads.
        worst = 0
        for name in sorted(os.listdir(os.path.join(ROOT, 'out', 'jars'))):
            with zipfile.ZipFile(os.path.join(ROOT, 'out', 'jars', name)) as z:
                for member in z.namelist():
                    if member.endswith('.class'):
                        data = z.read(member)
                        worst = max(worst, data[6] * 256 + data[7])
        print(('  ok   ' if worst == 52 else 'FAIL   ')
              + 'every class in every jar is Java 8 (class version %d)' % worst)
        if worst != 52:
            fails += 1

        # Built twice from the same commit, byte for byte the same both times. Without this the
        # checksum in the index changes on every run and says nothing about what is in the jar -
        # and a re-run of an unchanged plugin looks like a new artifact, which is what broke the
        # first build after this repo went source-only.
        before = {}
        for name in sorted(os.listdir(os.path.join(ROOT, 'out', 'jars'))):
            with open(os.path.join(ROOT, 'out', 'jars', name), 'rb') as f:
                before[name] = hashlib.sha256(f.read()).hexdigest()
        r = run(sys.executable, os.path.join(HERE, 'build.py'), cwd=ROOT)
        after = {}
        if r.returncode == 0:
            for name in sorted(os.listdir(os.path.join(ROOT, 'out', 'jars'))):
                with open(os.path.join(ROOT, 'out', 'jars', name), 'rb') as f:
                    after[name] = hashlib.sha256(f.read()).hexdigest()
        ok = r.returncode == 0 and before and before == after
        print(('  ok   ' if ok else 'FAIL   ')
              + 'the same commit builds byte-for-byte identical jars, twice running')
        if not ok:
            fails += 1
            for name in sorted(before):
                if before.get(name) != after.get(name):
                    print('       %s: %s then %s' % (name, before[name][:16],
                                                     (after.get(name) or 'missing')[:16]))

        client_jar = os.path.join(ROOT, 'out', 'client.jar')

        # 2. One manifest, broken one way at a time.
        print()
        print('2. manifests it must refuse')
        cases = [c for c in CASES if not only or only in c[0]]
        for what, changes, expected in cases:
            values = dict(GOOD)
            values.update(changes)
            repo = Repo(work + os.sep + re.sub(r'\W+', '_', what), client_jar)
            write_manifest(os.path.join(repo.dir, 'plugins', 'mytool.properties'), values)
            r = repo.build()
            output = r.stdout + r.stderr
            refused = r.returncode != 0
            said = expected.lower() in output.lower()
            if refused and said:
                print('  ok   %s' % what)
            elif refused:
                print('FAIL   %s - refused, but for a reason that does not mention %r'
                      % (what, expected))
                print('       ' + ' | '.join(l.strip() for l in output.split('\n')
                                             if 'FAIL' in l or 'build:' in l)[:300])
                fails += 1
            else:
                print('FAIL   %s - WAS ACCEPTED' % what)
                fails += 1

        # 3. An id that is not usable as a file name. Checked here rather than in the table above
        # because the id is the file NAME, so it cannot be expressed as a manifest key.
        print()
        print('3. ids it must refuse')
        for bad, why in (('has space', 'an id with a space in it'),
                         ('dots.in.it', 'an id with dots in it'),
                         ('x' * 41, 'an id longer than 40 characters')):
            repo = Repo(work + os.sep + 'id' + re.sub(r'\W+', '_', bad)[:20], client_jar)
            write_manifest(os.path.join(repo.dir, 'plugins', bad + '.properties'), dict(GOOD))
            r = repo.build()
            output = r.stdout + r.stderr
            # "dots.in.it.properties" splits on the LAST dot, so the id reads as "dots.in.it" and
            # the dots are what must be refused.
            if r.returncode != 0 and 'usable plugin id' in output:
                print('  ok   %s is refused' % why)
            else:
                print('FAIL   %s was accepted' % why)
                fails += 1

        # 4. The rule that makes a manifest worth anything: it may not promise less than the
        # code needs. Driven as a function rather than through a built jar, because getting a
        # source that declares apiLevel 4 into a commit of somebody else's repository is not
        # something a test can do - and the rule IS the function; its call site is one line that
        # every build above exercises.
        print()
        print('4. a manifest may not promise less than its jar needs')
        sys.path.insert(0, HERE)
        import build
        for built, declared, allowed in ((0, 0, True), (0, 1, True), (1, 1, True), (4, 9, True),
                                         (1, 0, False), (2, 1, False), (4, 1, False)):
            try:
                build.check_api_promise(built, declared)
                got = True
            except build.Fail:
                got = False
            what = ('a jar declaring %d under a manifest saying %d is %s'
                    % (built, declared, 'allowed' if allowed else 'refused'))
            if got == allowed:
                print('  ok   ' + what)
            else:
                print('FAIL   ' + what + ' - it was not')
                fails += 1

        # 5. Phone builds. The converter's verdicts are driven through a stand-in "java", so
        # every exit code is covered on any machine; the real converter runs below when this
        # machine has one (DP_PLUGIN_DEXER) and an Android SDK.
        print()
        print('5. phone builds')
        fails += phone_tests(work, build)

        print()
        print('ALL PASS' if fails == 0 else '%d FAILED' % fails)
        return 1 if fails else 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
