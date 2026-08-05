#!/bin/bash

# Credential Management System for Couchbase MCP Server
# Handles secure credential storage and retrieval

CREDENTIALS_DIR="${HOME}/.couchbase-mcp"
CREDENTIALS_FILE="${CREDENTIALS_DIR}/credentials.json"

# Initialize credentials directory
init_credentials() {
    if [[ ! -d "$CREDENTIALS_DIR" ]]; then
        mkdir -p "$CREDENTIALS_DIR"
        chmod 700 "$CREDENTIALS_DIR"
    fi

    if [[ ! -f "$CREDENTIALS_FILE" ]]; then
        echo '{}' > "$CREDENTIALS_FILE"
        chmod 600 "$CREDENTIALS_FILE"
    fi
}

# Get credentials for an environment
# Returns: username, password, and ssh_user via stdout (space-separated)
# Usage: read username password ssh_user <<< $(get_credentials "remote-tunnel")
get_credentials() {
    local env_name="$1"

    init_credentials

    # Check if credentials exist in cache
    if [[ -f "$CREDENTIALS_FILE" ]]; then
        local cached_username=$(jq -r --arg env "$env_name" '.[$env].username // empty' "$CREDENTIALS_FILE")
        local cached_password=$(jq -r --arg env "$env_name" '.[$env].password // empty' "$CREDENTIALS_FILE")
        local cached_ssh_user=$(jq -r --arg env "$env_name" '.[$env].ssh_user // empty' "$CREDENTIALS_FILE")

        if [[ -n "$cached_username" && -n "$cached_password" ]]; then
            echo "$cached_username $cached_password $cached_ssh_user"
            return 0
        fi
    fi

    # Credentials not found, return empty
    echo ""
    return 1
}

# Prompt for credentials if not cached
# Returns: username, password, and ssh_user via stdout (space-separated)
prompt_credentials() {
    local env_name="$1"
    local default_username="$2"
    local needs_ssh="$3"

    echo "Credentials not found for environment: $env_name" >&2
    echo "" >&2

    # Prompt for username
    if [[ -n "$default_username" ]]; then
        read -p "Username [$default_username]: " username
        username="${username:-$default_username}"
    else
        read -p "Username: " username
    fi

    # Prompt for password
    read -s -p "Password: " password
    echo "" >&2

    if [[ -z "$username" || -z "$password" ]]; then
        echo "Error: Username and password are required" >&2
        return 1
    fi

    # Prompt for SSH username if tunnel is needed
    local ssh_user=""
    if [[ "$needs_ssh" == "true" ]]; then
        local default_ssh_user="${USER}"
        echo "" >&2
        read -p "SSH Username [$default_ssh_user]: " ssh_user
        ssh_user="${ssh_user:-$default_ssh_user}"

        if [[ -z "$ssh_user" ]]; then
            echo "Error: SSH username is required for tunnel environments" >&2
            return 1
        fi
    fi

    echo "$username $password $ssh_user"
    return 0
}

# Save credentials to cache
save_credentials() {
    local env_name="$1"
    local username="$2"
    local password="$3"
    local ssh_user="$4"

    init_credentials

    # Update credentials file using jq
    local temp_file=$(mktemp)

    if [[ -n "$ssh_user" ]]; then
        jq --arg env "$env_name" \
           --arg user "$username" \
           --arg pass "$password" \
           --arg ssh "$ssh_user" \
           '.[$env] = {username: $user, password: $pass, ssh_user: $ssh}' \
           "$CREDENTIALS_FILE" > "$temp_file"
    else
        jq --arg env "$env_name" \
           --arg user "$username" \
           --arg pass "$password" \
           '.[$env] = {username: $user, password: $pass}' \
           "$CREDENTIALS_FILE" > "$temp_file"
    fi

    mv "$temp_file" "$CREDENTIALS_FILE"
    chmod 600 "$CREDENTIALS_FILE"

    echo "Credentials saved for $env_name" >&2
    return 0
}

# Clear credentials for an environment
clear_credentials() {
    local env_name="$1"

    if [[ ! -f "$CREDENTIALS_FILE" ]]; then
        echo "No credentials file found"
        return 1
    fi

    local temp_file=$(mktemp)
    jq --arg env "$env_name" 'del(.[$env])' "$CREDENTIALS_FILE" > "$temp_file"
    mv "$temp_file" "$CREDENTIALS_FILE"
    chmod 600 "$CREDENTIALS_FILE"

    echo "Credentials cleared for $env_name"
    return 0
}

# List all cached credentials
list_cached_credentials() {
    init_credentials

    if [[ ! -f "$CREDENTIALS_FILE" ]]; then
        echo "No cached credentials found"
        return 0
    fi

    local cached_envs=$(jq -r 'keys[]' "$CREDENTIALS_FILE")

    if [[ -z "$cached_envs" ]]; then
        echo "No cached credentials found"
        return 0
    fi

    echo "Cached credentials:"
    echo ""

    while IFS= read -r env; do
        local username=$(jq -r --arg env "$env" '.[$env].username' "$CREDENTIALS_FILE")
        local ssh_user=$(jq -r --arg env "$env" '.[$env].ssh_user // empty' "$CREDENTIALS_FILE")

        if [[ -n "$ssh_user" ]]; then
            echo "  $env: $username (SSH: $ssh_user)"
        else
            echo "  $env: $username"
        fi
    done <<< "$cached_envs"

    echo ""
    echo "Location: $CREDENTIALS_FILE"
    echo "To clear: ./switch.sh credentials clear <env-name>"

    return 0
}

# Clear all credentials
clear_all_credentials() {
    if [[ -f "$CREDENTIALS_FILE" ]]; then
        rm -f "$CREDENTIALS_FILE"
        echo "All credentials cleared"
        init_credentials
    else
        echo "No credentials file found"
    fi
    return 0
}

# Get or prompt for credentials
# This is the main function to use in switch.sh
# Returns: username, password, and ssh_user via stdout (space-separated)
get_or_prompt_credentials() {
    local env_name="$1"
    local default_username="$2"
    local needs_ssh="$3"

    # Try to get from cache first
    local creds=$(get_credentials "$env_name")

    if [[ -n "$creds" ]]; then
        echo "$creds"
        return 0
    fi

    # Not in cache, prompt user
    creds=$(prompt_credentials "$env_name" "$default_username" "$needs_ssh")

    if [[ $? -ne 0 || -z "$creds" ]]; then
        return 1
    fi

    # Save to cache
    read username password ssh_user <<< "$creds"
    save_credentials "$env_name" "$username" "$password" "$ssh_user"

    echo "$creds"
    return 0
}
