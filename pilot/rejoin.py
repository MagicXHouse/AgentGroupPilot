"""Recover only an unambiguous, local delegation path. No requests are sent here."""
from dataclasses import dataclass
import json
import time

from .coordination import context, delegation


def progress_log(job, kind, text):
    """Small, immutable snapshots inside the existing persisted job, across retries."""
    text = text.strip()
    if not text or '```agp' in text or '[[AGP_' in text or '```agp'.startswith(text):
        return
    if len(text) > 800:
        text = text[:500] + '\n…（节选）…\n' + text[-280:]
    entries = job.get('checkpoints', [])
    attempt = job.get('attempt', 1)
    if entries and (entries[-1]['kind'], entries[-1]['text'], entries[-1]['attempt']) == (kind, text, attempt):
        return
    return [*entries[-5:], dict(kind=kind, text=text, attempt=attempt, at=time.time())]


@dataclass
class Frame:
    job: dict
    step: int
    # Ordered replies. Exactly one missing slot is filled by the returning branch.
    replies: list


def eligible(job):
    return (job.get('source') not in ('你', '协作回传') and not job.get('targets')
            and not any(job.get(k) for k in ('studioMode', 'via', 'chatOnly', 'officeKind',
                                              'discussionOf', 'replacedBy', 'userStopped')))


def interrupted(board, jobs, leaf):
    """Old versions save 'stopped' on exit and 'unknown' after a crash.

    _reserve writes the complete child batch under the engine lock. A parent's
    successive turns are linked by the exact feedback array it received.
    Reject partial batches, changed sessions and unrelated work after the stop.
    """
    if (leaf['status'] not in ('unknown', 'stopped') or not eligible(leaf)
            or not leaf.get('retryLog') or not leaf.get('retryReason') or leaf.get('retryAt')):
        return
    try:
        return _frames(board, jobs, leaf)
    except (ValueError, KeyError, IndexError, TypeError, StopIteration):
        return


def _frames(board, jobs, leaf):
    flow, task = leaf['flow'], leaf['task']
    group = [j for j in jobs.values() if j['chain'] == leaf['chain']]
    if (group[0]['source'] != '你' or not group[0]['auto']
            or any(j.get('via') or j.get('officeKind') or j.get('studioMode') or j.get('chatOnly')
                   or j.get('userStopped') or j.get('discussionOf') or j['flow'] != flow
                   or j['task'] != task or j['status'] not in ('unknown', 'stopped', 'done') for j in group)):
        return
    # A takeover replaces one slot, never a second assignment in the batch.
    rows = []
    for j in group:
        if j.get('takeoverOf'):
            continue
        current = j
        while current.get('replacedBy'):
            nxt = jobs[current['replacedBy']]
            if (nxt.get('takeoverOf') != current['id'] or nxt['chain'] != leaf['chain']
                    or nxt['node'] != current['node'] or nxt['at'] <= current['at']):
                return
            current = nxt
        rows.append((j, current))
    if not any(j is leaf for _, j in rows):
        return
    by_node = {n: context(board, flow, task, n) for n in {j['node'] for _, j in rows}}
    # Earlier rounds of this member may already have been archived by takeover.
    # Only explicitly linked replacements can account for a changed session.
    current_sid = {n: ctx[3]['sid'] for n, ctx in by_node.items()}
    for original, j in reversed(rows):
        n = j['node']
        if current_sid[n] != j['sid'] or by_node[n][3]['tool'] != j['tool']:
            return
        current_sid[n] = original['sid']
    sids = {j['sid'] for j in group}
    seen = False
    for j in jobs.values():
        if j is group[0]:
            seen = True
        if seen and j['chain'] != leaf['chain'] and (j['sid'] in sids or j.get('retryOf') == group[0]['id']):
            return

    # Track dispatches by member. No replay of any earlier review or summary.
    parents, children, steps, latest = {}, {}, {}, {}
    for i, (original, j) in enumerate(rows):
        node, key = j['node'], j['id']
        steps[key] = 0
        if i and original['source'] == '协作回传':
            prev = latest[node]
            expected = [dict(name=by_node[n][2]['name'], reply=latest[n]['answer'])
                        for n in children[prev['id']]]
            if prev['status'] != 'done' or json.loads(j['text']) != expected:
                return
            steps[key] = steps[prev['id']] + 1
            if prev['id'] in parents:
                parents[key] = parents[prev['id']]
        elif i and key not in parents:
            return
        latest[node] = j
        if j is leaf:
            continue
        calls = delegation(j['answer'], {m['id'] for m in by_node[node][4]})
        if calls:
            children[key] = []
            for offset, call in enumerate(calls, 1):
                sent, child = rows[i + offset]
                if (sent['node'] != call['to'] or sent['text'] != call['message']
                        or sent['source'] != by_node[node][2]['name'] or child['id'] in parents):
                    return
                parents[child['id']] = j
                children[key].append(sent['node'])
    path, frames = {leaf['node']}, []
    cursor = leaf
    while cursor['id'] in parents:
        parent = parents[cursor['id']]
        node = parent['node']
        if node in path or parent['status'] == 'done' or steps[parent['id']] >= 3:
            return
        path.add(node)
        replies = []
        for n in children[parent['id']]:
            child = latest[n]
            if parents.get(child['id']) is not parent:
                return
            if child is not cursor and (child['status'] != 'done' or not child['answer']
                                        or child['id'] in children):
                return
            replies.append((by_node[n][2]['name'], None if child is cursor else child['answer']))
        if sum(text is None for _, text in replies) != 1:
            return
        frames.append(Frame(parent, steps[parent['id']], replies))
        cursor = parent
    pending = {j['id'] for _, j in rows if j['status'] != 'done'}
    if (not frames or len(frames) > 3 or cursor['node'] != group[0]['node']
            or pending != {leaf['id'], *(f.job['id'] for f in frames)}):
        return
    return frames
