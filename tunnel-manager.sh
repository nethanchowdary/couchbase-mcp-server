#!/bin/bash

# Unified Couchbase Tunnel Manager
# Handles single-node, multi-node, and direct connections

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TUNNEL_PID_DIR="/tmp"

# Standard Couchbase ports
CB_PORTS=(8091 8092 8093 8094 8095 8096 11210 11207)

# Colors for output
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
BLUE='\033[0;34m'
NC='\033[0m'

# Get PID file path for environment
get_pid_file() {
    local env_name="$1"
    echo "${TUNNEL_PID_DIR}/couchbase-tunnel-${env_name}.pid"
}

# Check if tunnel is running
is_tunnel_running() {
    local env_name="$1"
    local pid_file=$(get_pid_file "$env_name")

    if [[ -f "$pid_file" ]]; then
        local pid=$(cat "$pid_file")
        if ps -p "$pid" > /dev/null 2>&1; then
            return 0
        else
            rm -f "$pid_file"
            return 1
        fi
    fi

    return 1
}

# Setup localhost aliases for multi-node tunnels
setup_localhost_aliases() {
    local node_count="$1"

    # Skip if only 1 node (no aliases needed)
    if [[ $node_count -eq 1 ]]; then
        return 0
    fi

    echo "Setting up localhost aliases for $node_count nodes..."

    for i in $(seq 2 $node_count); do
        local alias_ip="127.0.0.$i"

        # Check if alias already exists
        if ! ifconfig lo0 | grep -q "$alias_ip"; then
            # Try non-interactive sudo first
            if sudo -n ifconfig lo0 alias "$alias_ip" up 2>/dev/null; then
                echo "  ✓ Created alias: $alias_ip"
            else
                echo "  ⚠ Could not create alias: $alias_ip (requires sudo)"
                echo "  Please run: sudo ifconfig lo0 alias $alias_ip up"
                return 1
            fi
        else
            echo "  ✓ Alias already exists: $alias_ip"
        fi
    done

    return 0
}

# Cleanup localhost aliases
cleanup_localhost_aliases() {
    local node_count="$1"

    echo "Cleaning up localhost aliases..."

    for i in $(seq 2 $node_count); do
        local alias_ip="127.0.0.$i"

        if ifconfig lo0 | grep -q "$alias_ip"; then
            # Try to remove alias, but don't fail if we can't (requires sudo)
            sudo -n ifconfig lo0 -alias "$alias_ip" 2>/dev/null
            if [[ $? -eq 0 ]]; then
                echo "  ✓ Removed alias: $alias_ip"
            else
                echo "  ⚠ Could not remove alias: $alias_ip (requires sudo, will persist)"
            fi
        fi
    done

    return 0
}

# Build SSH port forwarding arguments
build_port_forward_args() {
    local local_ip="$1"
    local remote_ip="$2"
    local args=""

    for port in "${CB_PORTS[@]}"; do
        args="$args -L ${local_ip}:${port}:[${remote_ip}]:${port}"
    done

    echo "$args"
}

# Setup multi-node tunnel
setup_multinode_tunnel() {
    local env_name="$1"
    local ssh_user="$2"
    local ssh_host="$3"
    local ssh_port="$4"
    local nodes_json="$5"

    echo "Setting up multi-node tunnel for $env_name..."

    # Parse nodes from JSON
    local node_count=$(echo "$nodes_json" | jq -r 'length')

    if [[ $node_count -eq 0 ]]; then
        echo "Error: No nodes defined for environment"
        return 1
    fi

    echo "  Nodes: $node_count"

    # Setup localhost aliases (skip 127.0.0.1 as it already exists)
    if [[ $node_count -gt 1 ]]; then
        setup_localhost_aliases "$node_count"
        if [[ $? -ne 0 ]]; then
            echo "Error: Failed to setup localhost aliases"
            return 1
        fi
    fi

    # Build SSH command with port forwards for all nodes
    local ssh_args=""

    for i in $(seq 0 $((node_count - 1))); do
        local local_ip=$(echo "$nodes_json" | jq -r ".[$i].local")
        local remote_ip=$(echo "$nodes_json" | jq -r ".[$i].remote")

        echo "  Mapping: $local_ip → $remote_ip"

        local port_forwards=$(build_port_forward_args "$local_ip" "$remote_ip")
        ssh_args="$ssh_args $port_forwards"
    done

    # Start SSH tunnel (specify key to avoid "too many authentication failures")
    local ssh_key="$HOME/.ssh/id_ed25519"
    local ssh_cmd="ssh -N -f -i $ssh_key -o IdentitiesOnly=yes -p $ssh_port $ssh_args ${ssh_user}@${ssh_host}"

    echo "Starting SSH tunnel..."
    eval "$ssh_cmd"

    if [[ $? -ne 0 ]]; then
        echo "Error: Failed to start SSH tunnel"
        cleanup_localhost_aliases "$node_count"
        return 1
    fi

    # Find SSH process PID (most recent matching process)
    sleep 1
    local pid=$(pgrep -n -f "ssh -N.*${ssh_user}@${ssh_host}")

    if [[ -z "$pid" ]]; then
        echo "Error: Could not find SSH tunnel process"
        cleanup_localhost_aliases "$node_count"
        return 1
    fi

    # Save PID file
    local pid_file=$(get_pid_file "$env_name")
    echo "$pid" > "$pid_file"
    echo "$node_count" >> "$pid_file"  # Store node count for cleanup

    echo "✓ SSH tunnel started (PID: $pid)"
    return 0
}

# Setup single-node tunnel
setup_singlenode_tunnel() {
    local env_name="$1"
    local ssh_user="$2"
    local ssh_host="$3"
    local ssh_port="$4"
    local remote_host="$5"

    echo "Setting up single-node tunnel for $env_name..."
    echo "  Remote host: $remote_host"

    # Build SSH command with port forwards
    local ssh_args=$(build_port_forward_args "127.0.0.1" "$remote_host")

    # Start SSH tunnel (specify key to avoid "too many authentication failures")
    local ssh_key="$HOME/.ssh/id_ed25519"
    local ssh_cmd="ssh -N -f -i $ssh_key -o IdentitiesOnly=yes -p $ssh_port $ssh_args ${ssh_user}@${ssh_host}"

    echo "Starting SSH tunnel..."
    eval "$ssh_cmd"

    if [[ $? -ne 0 ]]; then
        echo "Error: Failed to start SSH tunnel"
        return 1
    fi

    # Find SSH process PID
    sleep 1
    local pid=$(pgrep -n -f "ssh -N.*${ssh_user}@${ssh_host}")

    if [[ -z "$pid" ]]; then
        echo "Error: Could not find SSH tunnel process"
        return 1
    fi

    # Save PID file
    local pid_file=$(get_pid_file "$env_name")
    echo "$pid" > "$pid_file"
    echo "1" >> "$pid_file"  # Single node

    echo "✓ SSH tunnel started (PID: $pid)"
    return 0
}

# Start tunnel based on configuration
start_tunnel() {
    local env_name="$1"
    local tunnel_config="$2"

    # Check if tunnel is already running
    if is_tunnel_running "$env_name"; then
        echo "Tunnel already running for $env_name"
        return 0
    fi

    # Parse tunnel type
    local tunnel_type=$(echo "$tunnel_config" | jq -r '.type // empty')

    if [[ -z "$tunnel_type" || "$tunnel_type" == "null" ]]; then
        echo "No tunnel configuration (direct connection)"
        return 0
    fi

    # Parse SSH configuration
    local ssh_user=$(echo "$tunnel_config" | jq -r '.ssh_user')
    local ssh_host=$(echo "$tunnel_config" | jq -r '.ssh_host')
    local ssh_port=$(echo "$tunnel_config" | jq -r '.ssh_port')

    case "$tunnel_type" in
        multinode)
            local nodes=$(echo "$tunnel_config" | jq -c '.nodes')
            setup_multinode_tunnel "$env_name" "$ssh_user" "$ssh_host" "$ssh_port" "$nodes"
            return $?
            ;;

        singlenode)
            local remote_host=$(echo "$tunnel_config" | jq -r '.remote_host')
            setup_singlenode_tunnel "$env_name" "$ssh_user" "$ssh_host" "$ssh_port" "$remote_host"
            return $?
            ;;

        *)
            echo "Error: Unknown tunnel type: $tunnel_type"
            return 1
            ;;
    esac
}

# Stop tunnel for environment
stop_tunnel() {
    local env_name="$1"

    local pid_file=$(get_pid_file "$env_name")

    if [[ ! -f "$pid_file" ]]; then
        echo "No tunnel running for $env_name"
        return 0
    fi

    # Read PID and node count
    local pid=$(head -n 1 "$pid_file")
    local node_count=$(tail -n 1 "$pid_file")

    # Kill SSH process
    if ps -p "$pid" > /dev/null 2>&1; then
        echo "Stopping SSH tunnel (PID: $pid)..."
        kill "$pid"
        sleep 1

        # Force kill if still running
        if ps -p "$pid" > /dev/null 2>&1; then
            kill -9 "$pid"
        fi

        echo "✓ SSH tunnel stopped"
    else
        echo "SSH tunnel process not found (may have already stopped)"
    fi

    # Cleanup localhost aliases if multi-node
    if [[ "$node_count" -gt 1 ]]; then
        cleanup_localhost_aliases "$node_count"
    fi

    # Remove PID file
    rm -f "$pid_file"

    return 0
}

# Show tunnel status
show_status() {
    local env_name="$1"
    local tunnel_config="$2"

    if [[ -z "$tunnel_config" || "$tunnel_config" == "null" ]]; then
        echo "Tunnel: None (direct connection)"
        return 0
    fi

    local pid_file=$(get_pid_file "$env_name")

    if is_tunnel_running "$env_name"; then
        local pid=$(head -n 1 "$pid_file")
        echo -e "${GREEN}SSH Tunnel: RUNNING (PID: $pid)${NC}"

        # Show node mappings
        local tunnel_type=$(echo "$tunnel_config" | jq -r '.type')

        if [[ "$tunnel_type" == "multinode" ]]; then
            local nodes=$(echo "$tunnel_config" | jq -c '.nodes')
            local node_count=$(echo "$nodes" | jq -r 'length')

            for i in $(seq 0 $((node_count - 1))); do
                local local_ip=$(echo "$nodes" | jq -r ".[$i].local")
                local remote_ip=$(echo "$nodes" | jq -r ".[$i].remote")
                echo "  ✓ $local_ip → $remote_ip"
            done
        fi
    else
        echo -e "${RED}SSH Tunnel: NOT RUNNING${NC}"
    fi

    return 0
}

# Main command dispatcher
main() {
    local command="$1"

    case "$command" in
        start)
            local env_name="$2"
            local tunnel_config="$3"
            start_tunnel "$env_name" "$tunnel_config"
            ;;

        stop)
            local env_name="$2"
            stop_tunnel "$env_name"
            ;;

        status)
            local env_name="$2"
            local tunnel_config="$3"
            show_status "$env_name" "$tunnel_config"
            ;;

        *)
            echo "Usage: $0 {start|stop|status} <env-name> [tunnel-config-json]"
            echo ""
            echo "Commands:"
            echo "  start <env> <config>  - Start tunnel for environment"
            echo "  stop <env>            - Stop tunnel for environment"
            echo "  status <env> <config> - Show tunnel status"
            exit 1
            ;;
    esac
}

main "$@"
