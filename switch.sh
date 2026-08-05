#!/bin/bash

# Smart Couchbase Environment Switching System
# Switch between local, tunneled, and direct Couchbase environments

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CURRENT_ENV_FILE="$SCRIPT_DIR/.current_env"
ENVIRONMENTS_FILE="$SCRIPT_DIR/environments.json"
ENVIRONMENTS_LOCAL_FILE="$SCRIPT_DIR/environments.local.json"
ENVIRONMENTS_MERGED_FILE="$SCRIPT_DIR/.environments.merged.json"
TUNNEL_MANAGER="$SCRIPT_DIR/tunnel-manager.sh"

# Source credential management functions
source "$SCRIPT_DIR/lib/credentials.sh"

# Colors
GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m'

print_success() { echo -e "${GREEN}✓${NC} $1"; }
print_error() { echo -e "${RED}✗${NC} $1"; }
print_warning() { echo -e "${YELLOW}⚠${NC} $1"; }
print_info() { echo -e "${BLUE}ℹ${NC} $1"; }
print_header() { echo -e "${CYAN}$1${NC}"; }

# Build merged environments config (base + optional local overrides)
prepare_environments_file() {
    if [[ -f "$ENVIRONMENTS_LOCAL_FILE" ]]; then
        jq -s '
            {
                _comment: (.[0]._comment // "Merged from environments.json and environments.local.json"),
                environments: ((.[0].environments // {}) + (.[1].environments // {}))
            }
        ' "$ENVIRONMENTS_FILE" "$ENVIRONMENTS_LOCAL_FILE" > "$ENVIRONMENTS_MERGED_FILE"
        ENVIRONMENTS_FILE="$ENVIRONMENTS_MERGED_FILE"
    fi
}

# Check dependencies
check_dependencies() {
    if ! command -v jq &> /dev/null; then
        print_error "jq is required but not installed"
        echo "Install with: brew install jq"
        exit 1
    fi

    if [[ ! -f "$SCRIPT_DIR/environments.json" ]]; then
        print_error "environments.json not found"
        exit 1
    fi

    prepare_environments_file

    if [[ ! -f "$TUNNEL_MANAGER" ]]; then
        print_error "tunnel-manager.sh not found"
        exit 1
    fi
}

# Get current environment
get_current_env() {
    if [[ -f "$CURRENT_ENV_FILE" ]]; then
        cat "$CURRENT_ENV_FILE"
    else
        echo "local"
    fi
}

# Set current environment
set_current_env() {
    echo "$1" > "$CURRENT_ENV_FILE"
}

# Validate environment exists
validate_environment() {
    local env_name="$1"
    local exists=$(jq -r --arg env "$env_name" '.environments | has($env)' "$ENVIRONMENTS_FILE")

    if [[ "$exists" != "true" ]]; then
        return 1
    fi

    return 0
}

# Get environment configuration
get_env_config() {
    local env_name="$1"
    jq -c --arg env "$env_name" '.environments[$env]' "$ENVIRONMENTS_FILE"
}

# List all environments
list_environments() {
    print_header "Available Couchbase Environments"
    echo "===================================="
    echo ""

    local current=$(get_current_env)

    jq -r '.environments | to_entries[] | "\(.key)\t\(.value.name // .key)\t\(.value.type // "unknown")"' "$ENVIRONMENTS_FILE" | \
    while IFS=$'\t' read -r env name type; do
        if [[ "$current" == "$env" ]]; then
            echo "  • $env — $name ($type) * current"
        else
            echo "  • $env — $name ($type)"
        fi
    done

    echo ""
    if [[ -f "$ENVIRONMENTS_LOCAL_FILE" ]]; then
        print_info "Private environments loaded from environments.local.json"
        echo ""
    fi

    echo "Usage: ./switch.sh <env-name>"
    echo "Example: ./switch.sh remote-tunnel"
}

# Show environment status
show_status() {
    local current=$(get_current_env)
    local config=$(get_env_config "$current")

    if [[ -z "$config" || "$config" == "null" ]]; then
        print_error "Current environment not found: $current"
        return 1
    fi

    print_header "Couchbase Environment Status"
    echo "================================"
    echo ""

    local name=$(echo "$config" | jq -r '.name')
    local type=$(echo "$config" | jq -r '.type')
    local conn_string=$(echo "$config" | jq -r '.connection_string')

    print_info "Current: $current ($name)"
    print_info "Type: $type"
    echo ""

    # Show tunnel status if applicable
    local tunnel_config=$(echo "$config" | jq -c '.tunnel')

    if [[ "$tunnel_config" != "null" ]]; then
        $TUNNEL_MANAGER status "$current" "$tunnel_config"
        echo ""
    fi

    echo "Connection: $conn_string"

    # Show web UI URL (extract first host from connection string)
    if [[ "$tunnel_config" != "null" ]]; then
        echo "Web UI: http://127.0.0.1:8091"
    else
        local first_host=$(echo "$conn_string" | sed 's/couchbase:\/\///' | cut -d',' -f1)
        if [[ "$conn_string" == *":18091"* ]]; then
            echo "Web UI: http://${first_host%:18091}:18091"
        else
            echo "Web UI: http://${first_host}:8091"
        fi
    fi

    # Show username from .env
    if [[ -f "$SCRIPT_DIR/.env" ]]; then
        local username=$(grep "^CB_USERNAME=" "$SCRIPT_DIR/.env" | cut -d'=' -f2)
        echo "Username: $username"
    fi

    echo ""
    echo "Switch: ./switch.sh <env-name>"
    echo "List: ./switch.sh list"
    echo ""
    print_warning "Remember to restart MCP server after switching:"
    echo "  claude mcp restart couchbase"
}

# Prompt for read-only mode and disabled tools
prompt_security_settings() {
    echo ""
    print_header "Security Settings"
    echo "================================"
    echo ""

    # Prompt for read-only mode
    print_info "Read-only mode prevents all write operations (recommended for exploration)"
    read -p "Enable read-only mode? (Y/n): " read_only

    if [[ "$read_only" == "n" || "$read_only" == "N" ]]; then
        CB_READ_ONLY_MODE="false"
        print_warning "Read-only mode DISABLED - write operations will be available"
    else
        CB_READ_ONLY_MODE="true"
        print_success "Read-only mode ENABLED - database is protected from writes"
    fi

    echo ""

    # Prompt for disabled tools
    print_info "You can disable specific tools for additional safety"
    echo ""
    echo -e "${CYAN}Available write operation tools to disable:${NC}"
    echo "  • upsert_document_by_id       - Insert or update documents"
    echo "  • insert_document_by_id       - Create new documents"
    echo "  • replace_document_by_id      - Update existing documents"
    echo "  • delete_document_by_id       - Remove documents"
    echo "  • run_sql_plus_plus_query     - Execute N1QL queries (can include write queries)"
    echo "  • run_cluster_query           - Execute cluster-level queries"
    echo ""
    echo -e "${YELLOW}Example:${NC} upsert_document_by_id,delete_document_by_id"
    echo ""
    read -p "Tools to disable (comma-separated, or press Enter to skip): " disabled_tools

    if [[ -n "$disabled_tools" ]]; then
        CB_DISABLED_TOOLS="$disabled_tools"
        print_success "Disabled tools: $disabled_tools"
    else
        CB_DISABLED_TOOLS=""
        print_info "No tools disabled"
    fi

    echo ""
}

# Generate .env file
generate_env_file() {
    local env_name="$1"
    local config="$2"
    local username="$3"
    local password="$4"
    local read_only_mode="$5"
    local disabled_tools="$6"

    local conn_string=$(echo "$config" | jq -r '.connection_string')
    local timeout=$(echo "$config" | jq -r '.timeout_seconds')

    cat > "$SCRIPT_DIR/.env" << EOF
# Auto-generated by switch.sh for ${env_name}
# DO NOT EDIT MANUALLY - Use ./switch.sh to change environments

CB_CONNECTION_STRING=${conn_string}
CB_USERNAME=${username}
CB_PASSWORD=${password}
CB_TIMEOUT_SECONDS=${timeout}
CB_READ_ONLY_MODE=${read_only_mode}
CB_DISABLED_TOOLS=${disabled_tools}
CB_SKIP_WAIT_READY=true
LOG_LEVEL=INFO
COUCHBASE_SERVER_DIR=$(pwd)
EOF

    print_success "Generated .env file"
}

# Switch to environment
switch_environment() {
    local env_name="$1"
    local test_mode="$2"

    # Handle backward compatibility
    case "$env_name" in
        remote|staging|stage|r)
            print_info "Mapping '$env_name' to 'remote-tunnel'"
            env_name="remote-tunnel"
            echo ""
            ;;
        local|loc|l)
            env_name="local"
            ;;
    esac

    # Validate environment
    if ! validate_environment "$env_name"; then
        print_error "Unknown environment: $env_name"
        echo ""
        echo "Run './switch.sh list' to see all available environments"
        exit 1
    fi

    local config=$(get_env_config "$env_name")
    local name=$(echo "$config" | jq -r '.name')

    print_header "Switching to: $name ($env_name)"
    echo ""

    # Check if tunnel is needed
    local tunnel_config=$(echo "$config" | jq -c '.tunnel')
    local needs_ssh="false"
    if [[ "$tunnel_config" != "null" ]]; then
        needs_ssh="true"
    fi

    # Get credentials
    local default_username=$(echo "$config" | jq -r '.default_username')
    print_info "Getting credentials for $env_name..."

    local creds=$(get_or_prompt_credentials "$env_name" "$default_username" "$needs_ssh")

    if [[ $? -ne 0 || -z "$creds" ]]; then
        print_error "Failed to get credentials"
        exit 1
    fi

    read username password ssh_user <<< "$creds"
    echo ""

    # Stop old tunnel
    local current=$(get_current_env)
    if [[ "$current" != "$env_name" ]]; then
        print_info "Stopping tunnel for previous environment: $current"
        $TUNNEL_MANAGER stop "$current" 2>/dev/null || true
        echo ""
    fi

    # Start new tunnel
    if [[ "$tunnel_config" != "null" ]]; then
        print_info "Starting tunnel for $env_name..."

        # Update tunnel config with user-specific SSH username
        if [[ -n "$ssh_user" ]]; then
            tunnel_config=$(echo "$tunnel_config" | jq --arg user "$ssh_user" '.ssh_user = $user')
        fi

        if ! $TUNNEL_MANAGER start "$env_name" "$tunnel_config"; then
            print_error "Failed to start tunnel"
            exit 1
        fi
        echo ""
    else
        print_info "No tunnel needed (direct connection)"
        echo ""
    fi

    # Prompt for security settings
    if [[ "$test_mode" != "true" ]]; then
        prompt_security_settings

        # Generate .env
        generate_env_file "$env_name" "$config" "$username" "$password" "$CB_READ_ONLY_MODE" "$CB_DISABLED_TOOLS"

        # Update current environment
        set_current_env "$env_name"
        echo ""
    fi

    # Show success info
    print_success "Switched to: $name ($env_name)"
    echo ""

    local conn_string=$(echo "$config" | jq -r '.connection_string')
    echo "Connection: $conn_string"

    if [[ "$tunnel_config" != "null" ]]; then
        echo "Web UI: http://127.0.0.1:8091"
    else
        local first_host=$(echo "$conn_string" | sed 's/couchbase:\/\///' | cut -d',' -f1)
        if [[ "$conn_string" == *":18091"* ]]; then
            echo "Web UI: http://${first_host%:18091}:18091"
        else
            echo "Web UI: http://${first_host}:8091"
        fi
    fi

    echo "Username: $username"
    echo ""

    if [[ "$test_mode" != "true" ]]; then
        print_warning "Restart MCP server to apply changes:"
        echo "  claude mcp restart couchbase"
    else
        print_info "Test mode: .env file not updated"
    fi
}

# Manage credentials
manage_credentials() {
    local action="$1"
    local env_name="$2"

    case "$action" in
        list)
            list_cached_credentials
            ;;

        clear)
            if [[ -z "$env_name" ]]; then
                print_error "Environment name required"
                echo "Usage: ./switch.sh credentials clear <env-name>"
                exit 1
            fi

            clear_credentials "$env_name"
            ;;

        clear-all)
            read -p "Clear all cached credentials? (y/N): " confirm
            if [[ "$confirm" == "y" || "$confirm" == "Y" ]]; then
                clear_all_credentials
            else
                echo "Cancelled"
            fi
            ;;

        *)
            echo "Credential Management"
            echo ""
            echo "Usage: ./switch.sh credentials <action> [env-name]"
            echo ""
            echo "Actions:"
            echo "  list        List all cached credentials"
            echo "  clear <env> Clear credentials for specific environment"
            echo "  clear-all   Clear all cached credentials"
            ;;
    esac
}

# Show help
show_help() {
    cat << EOF
Smart Couchbase Environment Switching System

Usage: ./switch.sh <command> [options]

Commands:
  <env-name>              Switch to environment (e.g., remote-tunnel, local)
  list                    List all available environments
  status                  Show current environment status
  credentials <action>    Manage cached credentials
  help                    Show this help message

Environment Switching:
  ./switch.sh local              Switch to local Couchbase
  ./switch.sh remote-tunnel      Switch to tunneled remote cluster
  ./switch.sh remote-direct      Switch to direct remote connection

Testing:
  ./switch.sh <env> --test       Test connection without switching

Credential Management:
  ./switch.sh credentials list   Show cached credentials
  ./switch.sh credentials clear remote-tunnel
  ./switch.sh credentials clear-all

Backward Compatibility:
  ./switch.sh local              Local development
  ./switch.sh remote             Maps to remote-tunnel

Features:
  ✓ Configurable environments via environments.json
  ✓ Optional private overrides in environments.local.json (gitignored)
  ✓ Automatic SSH tunnel management
  ✓ Secure credential caching in ~/.couchbase-mcp/
  ✓ Multi-node cluster support
  ✓ Direct and tunneled connections

After switching environments, restart the MCP server:
  claude mcp restart couchbase

EOF
}

# Main script
main() {
    check_dependencies

    local command="${1:-status}"

    case "$command" in
        list)
            list_environments
            ;;

        status|stat|s)
            show_status
            ;;

        credentials|creds)
            manage_credentials "$2" "$3"
            ;;

        help|--help|-h)
            show_help
            ;;

        --test)
            print_error "Syntax: ./switch.sh <env-name> --test"
            exit 1
            ;;

        *)
            # Check if it's an environment name
            local test_mode="false"
            local env_name="$command"

            if [[ "$2" == "--test" ]]; then
                test_mode="true"
            fi

            switch_environment "$env_name" "$test_mode"
            ;;
    esac
}

main "$@"
