using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Threading;
using ClassIsland.Shared.Enums;
using ClassIsland.Shared.IPC;
using ClassIsland.Shared.IPC.Abstractions.Services;
using ClassIsland.Shared.Models.Profile;
using dotnetCampus.Ipc.CompilerServices.GeneratedProxies;

namespace ClassIslandIpcHelper
{
    /// <summary>
    /// Minimal ClassIsland IPC client. It writes newline-delimited JSON to
    /// stdout so the Python application only needs to consume standard output.
    /// </summary>
    internal static class Program
    {
        private const int SchemaVersion = 1;
        private static readonly object EmitLock = new object();
        private static readonly object StateLock = new object();
        private static readonly ManualResetEventSlim ExitRequested =
            new ManualResetEventSlim(false);
        private static IPublicLessonsService _lessons;
        private static Timer _heartbeat;
        private static long _sequence;
        private static string _lastSubject;
        private static string _lastStart;
        private static string _lastEnd;

        private static int Main(string[] args)
        {
            Console.OutputEncoding = new UTF8Encoding(false);
            StartParentMonitor(ParseParentProcessId(args));

            var client = new IpcClient();
            client.JsonIpcProvider.AddNotifyHandler(
                IpcRoutedNotifyIds.OnClassNotifyId,
                () => EmitSnapshotSafely("OnClass"));
            client.JsonIpcProvider.AddNotifyHandler(
                IpcRoutedNotifyIds.OnBreakingTimeNotifyId,
                () => EmitSnapshotSafely("OnBreakingTime"));
            client.JsonIpcProvider.AddNotifyHandler(
                IpcRoutedNotifyIds.OnAfterSchoolNotifyId,
                () => EmitSnapshotSafely("OnAfterSchool"));
            client.JsonIpcProvider.AddNotifyHandler(
                IpcRoutedNotifyIds.CurrentTimeStateChangedNotifyId,
                () => EmitSnapshotSafely("CurrentTimeStateChanged"));

            EmitStatus(false, "connecting", null);

            try
            {
                client.Connect().GetAwaiter().GetResult();
                _lessons = client.Provider.CreateIpcProxy<IPublicLessonsService>(
                    client.PeerProxy);

                client.PeerProxy.PeerConnectionBroken += (sender, eventArgs) =>
                {
                    _lessons = null;
                    EmitStatus(false, "ClassIsland 连接已断开", null);
                };
                client.PeerProxy.PeerReconnected += (sender, eventArgs) =>
                {
                    _lessons = client.Provider.CreateIpcProxy<IPublicLessonsService>(
                        client.PeerProxy);
                    EmitStatus(true, "ClassIsland 连接已恢复", null);
                    EmitSnapshotSafely("Reconnected");
                };

                EmitStatus(true, "ClassIsland 已连接", null);
                EmitSnapshotSafely("start");
                _heartbeat = new Timer(
                    _ => EmitSnapshotSafely("heartbeat"),
                    null,
                    TimeSpan.FromSeconds(10),
                    TimeSpan.FromSeconds(10));

                ExitRequested.Wait();
                return 0;
            }
            catch (Exception ex)
            {
                EmitStatus(false, "ClassIsland IPC 连接失败", ex.Message);
                Console.Error.WriteLine(ex);
                return 1;
            }
            finally
            {
                if (_heartbeat != null)
                {
                    _heartbeat.Dispose();
                }
            }
        }

        private static int ParseParentProcessId(string[] args)
        {
            for (var i = 0; i < args.Length - 1; i++)
            {
                int pid;
                if (string.Equals(args[i], "--parent-pid",
                        StringComparison.OrdinalIgnoreCase)
                    && int.TryParse(args[i + 1], NumberStyles.Integer,
                        CultureInfo.InvariantCulture, out pid))
                {
                    return pid;
                }
            }

            return -1;
        }

        private static void StartParentMonitor(int parentProcessId)
        {
            if (parentProcessId <= 0)
            {
                return;
            }

            var thread = new Thread(() =>
            {
                try
                {
                    using (var parent = Process.GetProcessById(parentProcessId))
                    {
                        parent.WaitForExit();
                    }
                }
                catch
                {
                    // The parent has already exited or cannot be inspected.
                }

                ExitRequested.Set();
            });
            thread.IsBackground = true;
            thread.Name = "classDesktopManager-parent-monitor";
            thread.Start();
        }

        private static void EmitSnapshotSafely(string trigger)
        {
            try
            {
                var lessons = _lessons;
                if (lessons == null)
                {
                    return;
                }

                var subject = lessons.CurrentSubject;
                var nextSubject = lessons.NextClassSubject;
                var state = lessons.CurrentState;
                var item = lessons.CurrentTimeLayoutItem;
                var nextItem = lessons.NextClassTimeLayoutItem;
                var isOnClass = state == TimeState.OnClass
                    && lessons.IsTimerRunning;
                var subjectName = IsUsableSubject(subject)
                    ? subject.Name.Trim()
                    : null;
                var start = FormatTime(item == null
                    ? (TimeSpan?)null
                    : item.StartTime);
                var end = FormatTime(item == null
                    ? (TimeSpan?)null
                    : item.EndTime);
                string lastSubject;
                string lastStart;
                string lastEnd;
                lock (StateLock)
                {
                    if (isOnClass && IsUsableSubject(subject))
                    {
                        _lastSubject = subjectName;
                        _lastStart = start;
                        _lastEnd = end;
                    }

                    lastSubject = _lastSubject;
                    lastStart = _lastStart;
                    lastEnd = _lastEnd;
                }

                var payload = new Dictionary<string, object>
                {
                    { "schema", SchemaVersion },
                    { "type", "state" },
                    { "source", "ClassIsland.IPC" },
                    { "trigger", trigger },
                    { "seq", Interlocked.Increment(ref _sequence) },
                    { "updated", DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() },
                    { "state", state.ToString() },
                    { "onClass", isOnClass },
                    { "subject", subjectName },
                    { "nextSubject", IsUsableSubject(nextSubject)
                        ? nextSubject.Name.Trim()
                        : null },
                    { "nextStart", FormatTime(nextItem == null
                        ? (TimeSpan?)null
                        : nextItem.StartTime) },
                    { "nextEnd", FormatTime(nextItem == null
                        ? (TimeSpan?)null
                        : nextItem.EndTime) },
                    { "lessonConfirmed", lessons.IsLessonConfirmed },
                    { "classPlanEnabled", lessons.IsClassPlanEnabled },
                    { "classPlanLoaded", lessons.IsClassPlanLoaded },
                    { "timerRunning", lessons.IsTimerRunning },
                    { "start", start },
                    { "end", end },
                    { "timeType", item == null ? -1 : item.TimeType },
                    { "breakName", item == null ? null : item.BreakName },
                    { "lastSubject", lastSubject },
                    { "lastStart", lastStart },
                    { "lastEnd", lastEnd }
                };

                Emit(payload);
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine(
                    "读取课程状态失败：" + ex);
            }
        }

        private static string FormatTime(TimeSpan? value)
        {
            return value.HasValue
                ? value.Value.ToString(@"hh\:mm\:ss", CultureInfo.InvariantCulture)
                : null;
        }

        private static bool IsUsableSubject(Subject subject)
        {
            if (subject == null || string.IsNullOrWhiteSpace(subject.Name))
            {
                return false;
            }

            var name = subject.Name.Trim();
            return name != "???"
                && name != "课间休息"
                && name != "放学";
        }

        private static void EmitStatus(bool connected, string detail,
            string error)
        {
            Emit(new Dictionary<string, object>
            {
                { "schema", SchemaVersion },
                { "type", "status" },
                { "source", "ClassIsland.IPC" },
                { "seq", Interlocked.Increment(ref _sequence) },
                { "updated", DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() },
                { "connected", connected },
                { "detail", detail },
                { "error", error }
            });
        }

        private static void Emit(Dictionary<string, object> payload)
        {
            var json = JsonSerializer.Serialize(payload);
            lock (EmitLock)
            {
                try
                {
                    Console.Out.WriteLine(json);
                    Console.Out.Flush();
                }
                catch (IOException)
                {
                    Environment.Exit(10);
                }
            }
        }
    }
}
