//go:build !windows

package main

import "errors"

func runService(string, func(), func()) error {
	return errors.New("-service is for the Windows isolated install")
}

func superviseEngine(string) {}

func stopEngine() {}
