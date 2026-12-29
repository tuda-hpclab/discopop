# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Runs the stages of a search on a cluster that is reached via SSH (``--executor cluster``,
design/autotuner_cluster.md). Search, LLMs and results stay on this computer; the cluster builds and runs.

:class:`ClusterSite` is the :class:`~.slurm_site.Site` of the login node, where ``cluster_remote.py`` answers its
requests. Without a connection the search pauses until there is a new login; Slurm jobs go on meanwhile, and their
results wait in files. Paths in results are those of the cluster and must not be used here.
"""

import json
import logging
import os
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

from discopop_library.Cluster.connection import Connection, ConnectionLost
from discopop_library.Cluster.helper import Helper, prepare_helper
from discopop_library.Cluster.project import RemoteProject, confirm_transfer
from discopop_library.Cluster.settings import KEEP, Cluster, ClusterError, cluster_directory
from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes.CodeConfiguration import project_manager_arguments
from discopop_library.EmpiricalAutotuning.cluster_remote import ANSWER
from discopop_library.EmpiricalAutotuning.executor import Job, print_at_end, print_line
from discopop_library.EmpiricalAutotuning.leaving import stop_unwatched
from discopop_library.EmpiricalAutotuning.output.progress import report_connection
from discopop_library.EmpiricalAutotuning.package import NodeResult, Package
from discopop_library.EmpiricalAutotuning.slurm import JobArray, QueueState, SlurmError, SlurmUnknown
from discopop_library.EmpiricalAutotuning.slurm_header import HEADER_FILE
from discopop_library.EmpiricalAutotuning.slurm_site import Phase, Site, Update, deferred_interrupt, new_exchange_name
from discopop_library.ProjectManager.configurations.builds import BuildKey
from discopop_library.ProjectManager.configurations.execution import merge_execution_records
from discopop_library.ProjectManager.services.reports import results_directory
from discopop_library.ProjectManager.services.unfinished_search import unfinished_search

logger = logging.getLogger("Autotuner")

# between two questions: after something new, while jobs run, and while all of them wait
FIRST_POLL_SECONDS = 2.0
RUNNING_POLL_SECONDS = 10.0
WAITING_POLL_SECONDS = 60.0
# between two looks at whether there is a new login (nothing is sent)
LOGIN_POLL_SECONDS = 2.0
REQUEST_SECONDS = 200.0
_ATTEMPTS = 5
_PAUSE_SECONDS = 5.0


def _ask(connection: Connection, helper: Helper, request: Dict[str, Any]) -> Dict[str, Any]:
    command = helper.command("from " + _REMOTE + " import main; main()")
    answer = connection.run(command, json.dumps(request), REQUEST_SECONDS)
    text = answer.stdout.rpartition("\n" + ANSWER + "\n")[2]
    try:
        data: Dict[str, Any] = json.loads(text)
    except ValueError:
        raise ClusterError(connection.cluster.name + " gave no answer:\n" + answer.stderr.strip()[-2000:])
    if "error" in data:
        raise (SlurmUnknown if data.get("unknown") else SlurmError)(data["error"])
    return data


_REMOTE = "discopop_library.EmpiricalAutotuning.cluster_remote"


def tidy(connection: Connection, helper: Helper, project: RemoteProject) -> None:
    """End and delete what an earlier search left on the cluster. ``project`` has to be locked."""
    if not project.exists():
        return
    for job_id in _ask(connection, helper, {"action": "tidy", "root": project.root})["cancelled"]:
        print_line("Cancelled the Slurm job " + job_id + " of an earlier search.")


def change_project(
    remote: RemoteProject, connection: Connection, action: Callable[[], None], discard: bool = False
) -> None:
    """Do ``action`` when no search uses the project any more, not even one that was killed. An unfinished search is
    an error unless ``discard`` is set."""
    lock = remote.lock()
    try:
        unfinished = None if discard else unfinished_search(remote.dot_discopop)
        if unfinished is not None and unfinished.cluster == connection.cluster.name:
            raise ClusterError(
                "This project has an unfinished search on "
                + unfinished.cluster
                + ". Go on with it (discopop_auto_tuner --resume) or give it up (--discard-unfinished) first."
            )
        if remote.exists():
            tidy(connection, prepare_helper(connection), remote)
        action()
    finally:
        lock.release()


class ClusterSite(Site):
    def __init__(self, arguments: AutotunerArguments, cluster: Cluster, run: str = "", resumed: bool = False) -> None:
        """Log in if necessary (``ssh`` asks for what it needs) and bring the project to the cluster. ``run`` names the
        directory of the search there; ``resumed``: it has one already."""
        self._resumed = resumed
        self._arguments = arguments
        self._cluster = cluster
        self._connection = Connection(cluster)
        self._project = RemoteProject(self._connection, arguments.project_path)
        self._lock = self._project.lock()
        self.poll_seconds = FIRST_POLL_SECONDS
        # the connection was lost when the search was to end: the next one, or discopop_cluster clean, tidies up
        self._abandoned = False
        # that could not be deleted yet
        self._copies: List[Dict[str, Any]] = []
        try:
            self._connection.login()
            while not self._prepared():
                self._wait_for_login()
        except BaseException:
            self._lock.release()
            raise
        self._directory = self._project.exchange + "/" + (run or new_exchange_name())

    def _prepared(self) -> bool:
        """Bring everything to the cluster; False if the connection was lost. Can be repeated."""
        try:
            self._helper = prepare_helper(self._connection)
            if not self._resumed:
                confirm_transfer(self._project, self._arguments.confirm_transfer)
                tidy(self._connection, self._helper, self._project)
            # when resumed, this changes nothing unless files were deleted there: the sources are the same
            self._project.sync()
        except ConnectionLost:
            return False
        return True

    # ── requests ─────────────────────────────────────────────────────────────

    def _remote_arguments(self, arguments: AutotunerArguments) -> Dict[str, Any]:
        return {**asdict(arguments), "dot_dp_path": self._project.project + "/.discopop"}

    def _request(self, action: str, **values: Any) -> Dict[str, Any]:
        """Waits for a new login if the connection is lost."""
        attempt = 0
        while True:
            try:
                # a Ctrl-C must not separate a submitted job from its id
                with deferred_interrupt():
                    return self._request_once(action, **values)
            except ConnectionLost:
                self._wait_for_login()
            except ClusterError as error:
                attempt += 1
                if attempt == _ATTEMPTS:
                    raise
                logger.warning(str(error) + "\nThe request is repeated.")
                time.sleep(_PAUSE_SECONDS)

    def _wait_for_login(self) -> None:
        name = self._cluster.name
        print_line(
            "  The connection to " + name + " is lost. The search pauses; submitted Slurm jobs go on. To continue, log "
            "in from another terminal: discopop_cluster login " + name
        )
        report_connection(name, False)
        while not self._connection.connected():
            time.sleep(LOGIN_POLL_SECONDS)
            stop_unwatched()
        report_connection(name, True)
        print_line("  Connected to " + name + " again.")

    def _request_at_end(self, action: str, **values: Any) -> Optional[Dict[str, Any]]:
        """For what the end of a search must not wait for; None if there is no answer. Without a connection, nothing
        more is sent or submitted."""
        if self._abandoned:
            return None
        try:
            return self._request_once(action, **values)
        except ConnectionLost:
            pass
        except (ClusterError, SlurmError) as error:
            logger.warning(str(error))
            return None
        self._abandoned = True
        name = self._cluster.name
        logger.warning(
            "No connection to "
            + name
            + ": Slurm jobs and copies of the project may be left there. The next search on "
            + name
            + " removes them, or (with everything else of the project): discopop_cluster clean "
            + name
        )
        return None

    def _request_once(self, action: str, **values: Any) -> Dict[str, Any]:
        arguments = self._remote_arguments(self._arguments)
        request = {"action": action, "directory": self._directory, "arguments": arguments}
        return _ask(self._connection, self._helper, {**request, **values})

    # ── Site ─────────────────────────────────────────────────────────────────

    def submit(
        self,
        phase: Phase,
        packages: Sequence[Package],
        exclusive: bool,
        parallel: int,
        after: Optional[str] = None,
    ) -> JobArray:
        if self._abandoned:
            # the search was ended without a connection: its result is what was measured
            raise KeyboardInterrupt
        self.poll_seconds = FIRST_POLL_SECONDS
        sent = [{**json.loads(p.to_json()), "arguments": self._remote_arguments(p.arguments)} for p in packages]
        header = os.path.join(cluster_directory(self._cluster.name), HEADER_FILE)
        answer = self._request(
            "submit",
            name=phase.name,
            packages=sent,
            exclusive=exclusive,
            parallel=parallel,
            after=after,
            header_place=header,
        )
        for warning in answer["warnings"]:
            logger.warning(warning)
        phase.logs = self._cluster.name + ":" + answer["logs"]
        return JobArray(**answer["array"])

    def poll(self, phase: Phase) -> Update:
        query = time.time() >= phase.next_query
        if query:
            phase.next_query = time.time() + RUNNING_POLL_SECONDS
        answer = self._request("poll", name=phase.name, packages=phase.packages, known=sorted(phase.known), query=query)
        phase.logs = self._cluster.name + ":" + answer["logs"]
        update = Update(ended=answer["ended"])
        for index, result in answer["results"].items():
            phase.known.add(int(index))
            update.results[int(index)] = NodeResult.from_json(json.dumps(result))
        for index, state in answer["states"].items():
            if phase.states.get(int(index)) != state:
                phase.states[int(index)] = update.states[int(index)] = state
        if answer["queue"] is not None:
            update.queue = QueueState(**answer["queue"])
        if update.states or update.results:
            self.poll_seconds = FIRST_POLL_SECONDS
        else:
            waiting = update.queue is not None and update.queue.running == 0 and update.queue.waiting > 0
            longest = WAITING_POLL_SECONDS if waiting else RUNNING_POLL_SECONDS
            self.poll_seconds = min(longest, 1.5 * self.poll_seconds)
        return update

    def cancel(self, phases: Sequence[Phase]) -> List[Phase]:
        with deferred_interrupt():
            print_at_end("  Cancelling the Slurm jobs on " + self._cluster.name + "...")
            answer = self._request_at_end("cancel", names=[phase.name for phase in phases])
        if answer is None:
            return []
        return [phase for phase in phases if phase.name in answer["cancelled"]]

    def usable(self, names: Sequence[str]) -> bool:
        return bool(self._request("usable", names=list(names))["usable"])

    def leave(self) -> None:
        self._lock.release()

    def store_records(self, phase: Phase) -> None:
        if self._abandoned:
            return
        records: List[str] = self._request("records", name=phase.name)["records"]
        with tempfile.TemporaryDirectory(prefix="discopop_records_") as directory:
            paths = [Path(directory, str(number)) for number in range(len(records))]
            for path, text in zip(paths, records):
                path.write_text(text)
            # apart from the executions on this computer, whose times cannot be compared with them
            results = results_directory(os.path.join(self._arguments.dot_dp_path, "project"), self._cluster.name)
            os.makedirs(results, exist_ok=True)
            merge_execution_records(
                project_manager_arguments(self._arguments, None), [str(path) for path in paths], results
            )

    def delete_copy(self, job: Job, copy_id: int) -> None:
        """Without a connection, it is made up for later: the search may go on after a new login."""
        self._copies.append({"job": asdict(job), "copy_id": copy_id})
        try:
            if self._connection.connected():
                self._request_once("delete_copies", copies=self._copies)
                self._copies = []
        except (ClusterError, SlurmError) as error:
            logger.debug("Copies are deleted later: " + str(error))

    def close(self, trees: Set[BuildKey], keep_logs: bool) -> None:
        # the build trees serve the next search
        deleted = [] if self._cluster.cleanup == KEEP else [asdict(key) for key in trees]
        try:
            if keep_logs:
                self._fetch_logs()
            if self._copies:
                self._request_at_end("delete_copies", copies=self._copies)
            closed = self._request_at_end("close", trees=deleted, keep_logs=False) is not None
            if closed and self._cluster.cleanup != KEEP:
                self._project.clean(self._cluster.cleanup)
        except ClusterError as error:
            logger.warning(str(error))
        finally:
            self._lock.release()

    def _fetch_logs(self) -> None:
        answer = self._request_at_end("logs")
        if answer is None:
            return
        run = self._cluster.name + "_" + os.path.basename(self._directory)
        directory = Path(self._arguments.dot_dp_path, "project", "builds", "slurm", run)
        for number, name in enumerate(sorted(answer["logs"])):
            # names of files on the cluster are not used as paths here
            directory.mkdir(parents=True, exist_ok=True)
            (directory / ("log_" + str(number) + ".txt")).write_text(name + "\n\n" + answer["logs"][name])
        print_line("The logs of the Slurm jobs were copied to " + str(directory.absolute()))
