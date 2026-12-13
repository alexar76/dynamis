//go:build windows

package main

import (
	"log"
	"os"
	"os/exec"
	"sync"
	"syscall"
	"time"
	"unsafe"
)

// The isolated Windows install runs this agent as a service under a virtual service account (NT SERVICE\<name>),
// with a write-restricted service SID, minimal privileges and a firewall rule for that SID (install.ps1). The agent
// starts the engine (ollama.exe serve) as its child inside a job object, so the engine runs with the same token and
// rules, and stopping the service ends every engine process too.

var (
	advapi32                          = syscall.NewLazyDLL("advapi32.dll")
	procStartServiceCtrlDispatcherW   = advapi32.NewProc("StartServiceCtrlDispatcherW")
	procRegisterServiceCtrlHandlerExW = advapi32.NewProc("RegisterServiceCtrlHandlerExW")
	procSetServiceStatus              = advapi32.NewProc("SetServiceStatus")
	kernel32                          = syscall.NewLazyDLL("kernel32.dll")
	procCreateJobObjectW              = kernel32.NewProc("CreateJobObjectW")
	procSetInformationJobObject       = kernel32.NewProc("SetInformationJobObject")
	procAssignProcessToJobObject      = kernel32.NewProc("AssignProcessToJobObject")
)

const (
	serviceWin32OwnProcess = 0x10
	stateStopped           = 1
	stateStopPending       = 3
	stateRunning           = 4
	controlStop            = 1
	controlShutdown        = 5
	acceptStop             = 1
	acceptShutdown         = 4

	jobLimitKillOnJobClose = 0x2000
	jobExtendedLimitInfo   = 9
	processSetQuota        = 0x0100
	processTerminate       = 0x0001
)

type serviceStatus struct {
	ServiceType, CurrentState, ControlsAccepted, Win32ExitCode, ServiceSpecificExitCode, CheckPoint, WaitHint uint32
}

type serviceTableEntry struct {
	name *uint16
	proc uintptr
}

type jobBasicLimit struct {
	PerProcessUserTimeLimit, PerJobUserTimeLimit int64
	LimitFlags                                   uint32
	MinimumWorkingSetSize, MaximumWorkingSetSize uintptr
	ActiveProcessLimit                           uint32
	Affinity                                     uintptr
	PriorityClass, SchedulingClass               uint32
}

type jobExtendedLimit struct {
	Basic                                                                    jobBasicLimit
	IoCounters                                                               [6]uint64
	ProcessMemoryLimit, JobMemoryLimit, PeakProcessMemoryUsed, PeakJobMemory uintptr
}

var svc struct {
	name   string
	handle uintptr
	run    func()
	stop   func()
}

func setServiceState(state, accepts uint32) {
	st := serviceStatus{ServiceType: serviceWin32OwnProcess, CurrentState: state, ControlsAccepted: accepts}
	procSetServiceStatus.Call(svc.handle, uintptr(unsafe.Pointer(&st)))
}

func serviceHandler(control, eventType, eventData, context uintptr) uintptr {
	if control == controlStop || control == controlShutdown {
		setServiceState(stateStopPending, 0)
		go func() {
			if svc.stop != nil {
				svc.stop()
			}
			log.Print("service stopped")
			setServiceState(stateStopped, 0)
			os.Exit(0)
		}()
	}
	return 0
}

func serviceMain(argc, argv uintptr) uintptr {
	name, _ := syscall.UTF16PtrFromString(svc.name)
	h, _, err := procRegisterServiceCtrlHandlerExW.Call(uintptr(unsafe.Pointer(name)), syscall.NewCallback(serviceHandler), 0)
	if h == 0 {
		log.Printf("RegisterServiceCtrlHandlerEx: %v", err)
		return 0
	}
	svc.handle = h
	setServiceState(stateRunning, acceptStop|acceptShutdown)
	svc.run()
	setServiceState(stateStopped, 0)
	return 0
}

// runService hands this process to the service control manager and runs run() as the service's work.
func runService(name string, run, stop func()) error {
	svc.name, svc.run, svc.stop = name, run, stop
	n, _ := syscall.UTF16PtrFromString(name)
	table := []serviceTableEntry{{n, syscall.NewCallback(serviceMain)}, {nil, 0}}
	if r, _, err := procStartServiceCtrlDispatcherW.Call(uintptr(unsafe.Pointer(&table[0]))); r == 0 {
		return err
	}
	return nil
}

var engineJob struct {
	sync.Mutex
	handle syscall.Handle
}

func newKillOnCloseJob() (syscall.Handle, error) {
	h, _, err := procCreateJobObjectW.Call(0, 0)
	if h == 0 {
		return 0, err
	}
	info := jobExtendedLimit{Basic: jobBasicLimit{LimitFlags: jobLimitKillOnJobClose}}
	if r, _, err := procSetInformationJobObject.Call(h, jobExtendedLimitInfo, uintptr(unsafe.Pointer(&info)), unsafe.Sizeof(info)); r == 0 {
		syscall.CloseHandle(syscall.Handle(h))
		return 0, err
	}
	return syscall.Handle(h), nil
}

// superviseEngine runs `exe serve` inside a kill-on-close job and restarts it when it exits, until stopEngine.
func superviseEngine(exe string) {
	job, err := newKillOnCloseJob()
	if err != nil {
		log.Printf("engine job object: %v", err)
		return
	}
	engineJob.Lock()
	engineJob.handle = job
	engineJob.Unlock()
	backoff := 2 * time.Second
	for {
		cmd := exec.Command(exe, "serve")
		cmd.Env = os.Environ()
		cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000} // CREATE_NO_WINDOW
		started := time.Now()
		if err := cmd.Start(); err != nil {
			log.Printf("engine start: %v", err)
		} else {
			if ph, err := syscall.OpenProcess(processSetQuota|processTerminate, false, uint32(cmd.Process.Pid)); err == nil {
				if r, _, err := procAssignProcessToJobObject.Call(uintptr(job), uintptr(ph)); r == 0 {
					log.Printf("engine job assignment: %v", err)
				}
				syscall.CloseHandle(ph)
			}
			log.Printf("engine started: %s serve (pid %d)", exe, cmd.Process.Pid)
			err = cmd.Wait()
			log.Printf("engine exited: %v", err)
		}
		if time.Since(started) > time.Minute {
			backoff = 2 * time.Second
		}
		time.Sleep(backoff)
		if backoff < time.Minute {
			backoff *= 2
		}
	}
}

func stopEngine() {
	engineJob.Lock()
	defer engineJob.Unlock()
	if engineJob.handle != 0 {
		syscall.CloseHandle(engineJob.handle) // kill-on-close: every process of the engine ends here
		engineJob.handle = 0
	}
}
